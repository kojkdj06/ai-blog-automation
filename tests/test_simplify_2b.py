"""Offline tests for the real-page corrections of simplify-2.

Fixture: tests/fixtures/simplify_2_pages.json holds the extracted text of three real public pages
(KDI EIEC, korea.kr briefing, Seoul news) with every phone number replaced by a fake one. Nothing here
opens a network connection and no Gemini request is sent.
"""
import json
from hashlib import sha256
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import gemini_operating as gemini
from manual_sources import make_source, validate_sources
import web_batch

PAGES = json.loads((Path(__file__).parent / 'fixtures' / 'simplify_2_pages.json').read_text(encoding='utf-8'))
FAKE_PHONE = '031-555-'


def registered(page, *, source_id=None):
    title = web_batch.site_title(page['title'])
    row = make_source(title, page['publisher'], url=page['url'], published_at=page['published_at'], text=page['text'],
                      clean_text=web_batch.clean_text(title, page['text']), published_basis=page['published_basis'])
    if source_id:
        row['source_id'] = source_id
    return row


class SiteTitleTests(unittest.TestCase):
    def test_site_suffixes_are_removed(self):
        self.assertEqual(web_batch.site_title('가나다라마바사아 자료 - 보도자료 | 브리핑룸 | 정책브리핑'), '가나다라마바사아 자료')
        self.assertEqual(web_batch.site_title('가나다라마바사아 자료 | 경제정책자료 |KDI 센터'), '가나다라마바사아 자료')
        self.assertEqual(web_batch.site_title('가나다라마바사아 자료 < 행정 | 서울특별시'), '가나다라마바사아 자료')

    def test_hyphens_inside_words_and_short_remainders_are_kept(self):
        self.assertEqual(web_batch.site_title('COVID-19 대응 지침 안내문'), 'COVID-19 대응 지침 안내문')
        self.assertEqual(web_batch.site_title('2026 - 2027 계획 안내'), '2026 - 2027 계획 안내')
        self.assertEqual(web_batch.site_title('안내 | 기관'), '안내 | 기관')

    def test_real_titles(self):
        self.assertEqual([web_batch.site_title(page['title']) for page in PAGES], [
            '공무원이 직접 만드는 AI 행정혁신 ‘AI 정부 실험실’에서 시작된다',
            '현장의 불편, 공무원이 AI로 직접 해결한다 현업 공무원이 바이브 코딩으로 구현한 「국정ON」, 공무원 주도 AI 업무혁신 사례',
            '직원 63％ 생성형 AI 활용…효율성 제고 성과로 AI 행정 지원 확대'])


class RealPageCleaningTests(unittest.TestCase):
    def cleaned(self, index):
        page = PAGES[index]
        return page, web_batch.clean_text(web_batch.site_title(page['title']), page['text'])

    def test_every_page_starts_at_its_title_line(self):
        for index in range(3):
            page, cleaned = self.cleaned(index)
            self.assertTrue(cleaned.startswith(web_batch.site_title(page['title'])), index)
            self.assertLess(len(cleaned), len(page['text']))

    def test_menu_before_the_title_is_gone(self):
        self.assertNotIn('브리핑룸\n\n보도자료\n\n사실은 이렇습니다', self.cleaned(1)[1])
        self.assertNotIn('컨텐츠 건너뛰기', self.cleaned(2)[1])
        self.assertNotIn('최신자료', self.cleaned(0)[1])
        # the original is untouched
        self.assertIn('컨텐츠 건너뛰기', PAGES[2]['text'])

    def test_footer_blocks_are_gone_but_the_article_end_stays(self):
        _, kdi = self.cleaned(0)
        self.assertNotIn('관련 주제 자료', kdi)
        self.assertNotIn('많이 본 자료', kdi)
        self.assertTrue(kdi.rstrip().endswith('지속 추진할 계획임.'))
        _, korea = self.cleaned(1)
        for noise in ('공공누리', '저작권법 제37조', '운영원칙', '실시간 인기뉴스', '이전다음기사'):
            self.assertNotIn(noise, korea)
        self.assertIn('김민(', korea.rstrip().splitlines()[-1])
        _, seoul = self.cleaned(2)
        for noise in ('댓글은 자유롭게', '응답소 누리집', '공공누리', '추천하기'):
            self.assertNotIn(noise, seoul)
        self.assertIn('고도화하겠다', seoul)

    def test_result_is_a_subset_of_original_lines_and_registers(self):
        for page in PAGES:
            title = web_batch.site_title(page['title'])
            cleaned = web_batch.clean_text(title, page['text'])
            self.assertTrue(set(cleaned.split('\n')) <= set(page['text'].split('\n')))
            validate_sources([registered(page)])

    def test_registered_row_keeps_original_text_and_hash(self):
        for page in PAGES:
            row = registered(page)
            self.assertEqual(row['text'], page['text'])
            self.assertEqual(row['sha256'], sha256(page['text'].encode('utf-8')).hexdigest())
            self.assertTrue(row['clean_text'])
            self.assertEqual(row['title'], web_batch.site_title(page['title']))


class SafetyCheckTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('gemini_operating.check_web_provenance', return_value={'status': 'unchanged'}))
        self.rows = [registered(page, source_id=str(uuid4())) for page in PAGES]

    def blocked(self, text, **kwargs):
        with self.assertRaises(gemini.GeminiError) as caught:
            gemini._sensitive(text, **kwargs)
        self.assertIn('SOURCE_VALIDATION', str(caught.exception))

    def test_https_is_not_a_drive_path_but_real_drive_paths_still_block(self):
        gemini._sensitive('주소는 https://example.org/a 와 http://x.kr 입니다.')
        for text in ('C:\\Users\\me\\a.txt', 'D:/data/x', 'file:///etc/passwd', 'a C:\\temp'):
            self.blocked(text)
            self.blocked(text, public=True)

    def test_all_three_real_pages_pass_the_public_check_and_are_selected(self):
        for page in PAGES:
            self.assertFalse(gemini._public_blocked(page['text']), page['url'])
        self.assertEqual(gemini.default_generation_sources(self.rows, root=self.root),
                         [row['source_id'] for row in self.rows])

    def test_source_ids_are_not_scanned(self):
        # hex groups that look like a phone number must not block a source
        tricky = ['01234567-0304-5678-9abc-def012345678', 'abcdef01-0304-5678-0201-123456789012',
                  '12345678-0123-4567-8901-234567890123']
        page = dict(PAGES[0])
        for source_id in tricky:
            row = registered(page, source_id=source_id)
            self.assertEqual(gemini.default_generation_sources([row], root=self.root), [source_id])
            gemini.prepare_generation('가상 주제', '', [row], root=self.root)

    def test_secrets_resident_numbers_and_keys_still_block_in_public_text(self):
        for secret in ('주민번호 900101-1234567', 'AIza' + 'A' * 30, 'sk-' + 'a' * 20, 'api_key: abcdefgh1234',
                       'password = hunter22222', '-----BEGIN RSA PRIVATE KEY-----', 'bearer abcdefgh1234'):
            self.blocked(secret, public=True)
            paragraphs = PAGES[0]['text'].split('\n\n')
            page = dict(PAGES[0], text='\n\n'.join(paragraphs[:4] + [secret] + paragraphs[4:]))
            row = registered(page, source_id=str(uuid4()))
            self.assertEqual(gemini.default_generation_sources([row], root=self.root), [], secret)
            with self.assertRaises(gemini.GeminiError):
                gemini.prepare_generation('가상 주제', '', [row], root=self.root)

    def test_privacy_words_block_everywhere_except_public_source_text(self):
        for word in ('개인정보', '비공개 자료', '내부 문서', '대외비', '기밀', '주민등록번호', '계좌번호'):
            self.blocked(word)  # notes, topic and anything else stay strict
            gemini._sensitive(word, public=True)
        with self.assertRaises(gemini.GeminiError):
            gemini.prepare_generation('가상 주제', '참고 메모입니다', self.rows, root=self.root)
        for word in ('개인정보', '비공개', '내부 문서', '대외비', '기밀'):
            with self.assertRaises(gemini.GeminiError, msg=word):
                gemini.prepare_generation('가상 주제', word, self.rows, root=self.root)  # notes: never sent

    def test_topic_may_contain_privacy_words_without_a_network_call(self):
        topic = '공공기관 생성형 AI 활용 시 지켜야 할 보안·개인정보 수칙'
        with patch('gemini_operating.post_gemini') as post, patch('socket.create_connection') as net:
            body = gemini.prepare_generation(topic, '', self.rows, root=self.root)
        post.assert_not_called()
        net.assert_not_called()
        self.assertIn('개인정보', body.decode('utf-8') if isinstance(body, bytes) else str(body))
        for word in ('비공개 자료 관리', '내부 문서 보안', '대외비 취급', '기밀 유지', '주민등록번호 보호', '계좌번호 관리'):
            gemini.prepare_generation('공공기관 ' + word + ' 안내', '', self.rows, root=self.root)

    def test_topic_still_blocks_contacts_resident_numbers_keys_and_local_paths(self):
        for secret in ('문의 031-555-0101', '담당 someone@example.org', '주민번호 900101-1234567 보호',
                       'AIza' + 'A' * 30, 'sk-' + 'a' * 20, 'api_key: abcdefgh1234', 'password = hunter22222',
                       'bearer abcdefgh1234', r'C:\Users\x\a.txt', 'file:///etc/x'):
            with self.assertRaises(gemini.GeminiError, msg=secret):
                gemini.prepare_generation('개인정보 수칙 ' + secret, '', self.rows, root=self.root)
        with patch.dict('os.environ', {'GEMINI_API_KEY': 'secret-value-123456'}):
            with self.assertRaises(gemini.GeminiError):
                gemini.prepare_generation('개인정보 secret-value-123456', '', self.rows, root=self.root)

    def test_contacts_still_block_outside_source_text(self):
        self.blocked('문의 031-555-0101')
        self.blocked('mail me: someone@example.org')

    def test_environment_secrets_still_block(self):
        with patch.dict('os.environ', {'GEMINI_API_KEY': 'secret-value-123456'}):
            self.blocked('x secret-value-123456 y', public=True)


class RealPageGenerationRequestTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('gemini_operating.check_web_provenance', return_value={'status': 'unchanged'}))
        self.rows = [registered(page, source_id=str(uuid4())) for page in PAGES]

        def refuse(*args, **kwargs):
            raise AssertionError('network access attempted')
        self.enterContext(patch.object(socket.socket, 'connect', refuse))
        self.enterContext(patch('socket.getaddrinfo', refuse))

    def request(self, rows=None):
        body = gemini.prepare_generation('공무원 생성형 AI 활용', '', rows or self.rows, root=self.root)
        text = json.loads(body)['contents'][0]['parts'][0]['text']
        return body, json.loads(text)

    def test_three_pages_build_one_request_without_network(self):
        body, data = self.request()
        summary = gemini.generation_summary(body)
        self.assertEqual(summary['sources'], 3)
        self.assertLessEqual(len(body) + 1024, gemini.MAX_INPUT['generation'])
        for excerpt, page in zip(data['evidence_excerpts'], PAGES):
            self.assertTrue(excerpt['excerpt'].startswith(web_batch.site_title(page['title'])[:20]))
            self.assertEqual(excerpt['title'], web_batch.site_title(page['title']))
            self.assertGreater(len(excerpt['excerpt']), 600)

    def test_each_page_alone_also_builds(self):
        for row in self.rows:
            body, data = self.request([row])
            self.assertEqual(gemini.generation_summary(body)['sources'], 1)

    def test_contacts_are_masked_in_the_request_but_not_in_the_stored_rows(self):
        body, _ = self.request()
        wire = body.decode('utf-8')
        self.assertNotIn(FAKE_PHONE, wire)
        self.assertIn(gemini.CONTACT_MASK, wire)
        for row, page in zip(self.rows, PAGES):
            self.assertEqual(row['text'], page['text'])
            self.assertEqual(row['sha256'], sha256(page['text'].encode('utf-8')).hexdigest())
        self.assertIn(FAKE_PHONE, PAGES[2]['text'])

    def test_emails_are_masked_too(self):
        page = dict(PAGES[0], text=PAGES[0]['text'] + '\n\n문의: tester@example.org')
        row = registered(page, source_id=str(uuid4()))
        body, _ = self.request([row])
        self.assertNotIn('tester@example.org', body.decode('utf-8'))

    def test_privacy_words_in_the_public_pages_do_not_block_the_request(self):
        self.assertIn('개인정보', PAGES[2]['text'])
        self.assertIn('주민등록번호', PAGES[1]['text'])
        body, data = self.request()
        self.assertTrue(body)

    def test_generated_text_may_discuss_privacy_but_never_contain_secrets(self):
        gemini._sensitive('개인정보와 내부 문서 유출을 막는 보안 필터링을 소개합니다.', stage='response_safety', public=True)
        with self.assertRaises(gemini.GeminiError):
            gemini._sensitive('키는 AIza' + 'B' * 30, stage='response_safety', public=True)


if __name__ == '__main__':
    unittest.main()
