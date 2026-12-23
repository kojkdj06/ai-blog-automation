"""Offline tests: generation length/structure instructions, output limit, response contact check, "## " headings.

Gemini transport is mocked; nothing is sent.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from check_summary import build as build_summary
from claim_review import review_claims
import gemini_operating as gemini
import gemini_usage as usage
from manual_sources import make_source
import publication
from test_gemini_operating import KEY, response
from test_semantic_review import DRAFT


class GenerationBase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'AIBlogAutomation' / 'gemini-free-v1' / 'usage.sqlite3'
        usage.initialize(self.path)
        env = dict(AIBLOG_AI_MODE='free', GEMINI_FREE_ENABLE='1', GEMINI_API_KEY=KEY,
                   GEMINI_FREE_KEY_SHA256=sha256(KEY.encode()).hexdigest(),
                   GEMINI_FREE_CONFIRMED_AT=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
                   GEMINI_FREE_LIMITS=json.dumps(usage.APP_LIMITS))
        self.enterContext(patch.dict(os.environ, env))
        self.enterContext(patch('gemini_operating.ledger_path', return_value=self.path))
        self.enterContext(patch('gemini_operating.check_web_provenance', return_value={'status': 'unchanged'}))
        self.source = make_source('가상 공개 안내', '가상 기관', url='https://www.example.org/notice', text=DRAFT)
        self.cite = '[자료 ID: ' + self.source['source_id'] + ']'

    calls = 0

    def body(self):
        type(self).calls += 1  # a distinct topic per request: an identical request is never sent twice
        return gemini.prepare_generation(f'가상 정책 안내 {self.calls}', '', [self.source], root=self.root)

    def send(self, draft):
        # A fresh ledger per call: the app's daily output budget (20,000 tokens) is not what these tests check.
        body = self.body()
        folder = self.enterContext(tempfile.TemporaryDirectory(dir=self.root))
        ledger = Path(folder) / 'AIBlogAutomation' / 'gemini-free-v1' / 'usage.sqlite3'
        usage.initialize(ledger)
        value = dict(draft=draft, source_ids=[self.source['source_id']])
        consent = gemini.approve(body, str(uuid4()), public_confirmed=True)
        with (patch('gemini_operating.ledger_path', return_value=ledger),
              patch('gemini_operating.post_gemini', return_value=response(value))):
            return gemini.send_generation(body, consent)


class InstructionAndLimitTests(GenerationBase):
    def test_instructions_ask_for_length_structure_subheadings_and_citations(self):
        wire = json.loads(self.body())
        text = wire['systemInstruction']['parts'][0]['text']
        for phrase in ('1,500~2,500자', '도입', '소제목', '"## "', '공통점과 시사점', '마무리',
                       '무엇을, 누가, 언제, 수치', '[자료 ID: <source_id>]', '새로운 사실이나 수치는 만들지',
                       '제공된 구절만 인용하고'):  # the last one is the pre-existing rule
            self.assertIn(phrase, text)

    def test_request_and_daily_limits_are_fixed(self):
        self.assertEqual(gemini.LIMITS, {'generation': 4096, 'review': 4000})
        self.assertEqual(json.loads(self.body())['generationConfig']['maxOutputTokens'], 4096)
        self.assertEqual(gemini.MAX_INPUT, {'generation': 64000, 'review': 16000})
        self.assertEqual(usage.APP_LIMITS, dict(rpm=2, input_tpm=128000, rpd=10, requests_month=100,
                                                input_tpd=256000, output_tpd=20000))

    def test_the_launcher_hands_over_the_same_limits_and_asks_the_person_to_check_them(self):
        launcher = (Path(__file__).resolve().parents[1] / 'scripts' / 'Start-AIBlog-GeminiFree-Prompt.ps1'
                    ).read_text(encoding='utf-8-sig')
        handed = re.search(r"GEMINI_FREE_LIMITS = '(\{[^']+\})'", launcher).group(1)
        self.assertEqual(json.loads(handed), usage.APP_LIMITS)
        limits = usage.APP_LIMITS
        self.assertIn(f"분당 {limits['rpm']}건·입력 {limits['input_tpm']:,}토큰, 하루 {limits['rpd']}건", launcher)

    def test_reservation_uses_the_new_output_limit_and_a_replay_is_still_refused(self):
        body = self.body()
        value = dict(draft='정책을 안내합니다. ' + self.cite, source_ids=[self.source['source_id']])
        with patch('gemini_operating.post_gemini', return_value=response(value)) as post:
            gemini.send_generation(body, gemini.approve(body, str(uuid4()), public_confirmed=True))
            with self.assertRaisesRegex(gemini.GeminiError, '같은 Gemini 요청'):
                gemini.send_generation(body, gemini.approve(body, str(uuid4()), public_confirmed=True))
        post.assert_called_once()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT reserved_output FROM attempts').fetchall(), [(4096,)])

    def test_the_request_still_fits_the_input_limit_with_eight_sources(self):
        rows = [make_source(f'공개 자료 {n}', '가상 기관', url=f'https://www.example.org/{n}', text=DRAFT * 20)
                for n in range(8)]
        body = gemini.prepare_generation('가상 주제', '', rows, root=self.root)
        self.assertLessEqual(len(body) + 1024, gemini.MAX_INPUT['generation'])


class ResponseContactTests(GenerationBase):
    def blocked(self, draft):
        with self.assertRaises(gemini.GeminiDiagnosticError) as caught:
            self.send(draft)
        self.assertEqual(caught.exception.details['reason_code'], 'SENSITIVE_CONTENT')
        self.assertEqual(caught.exception.details['stage'], 'response_safety')

    def test_phone_numbers_and_emails_in_the_generated_draft_are_blocked(self):
        self.blocked('문의는 031-555-0101 로 하세요. ' + self.cite)
        self.blocked('본문입니다.\n\n담당 02-2133-2954\n\n' + self.cite)  # after an escaped newline
        self.blocked('메일 someone@example.org 로 보내세요. ' + self.cite)

    def test_secrets_are_still_blocked_in_the_generated_draft(self):
        self.blocked('키는 AIza' + 'C' * 30 + ' 입니다. ' + self.cite)
        self.blocked('주민번호 900101-1234567 ' + self.cite)

    def test_privacy_words_alone_do_not_block_the_generated_draft(self):
        draft = '개인정보와 내부 문서의 유출을 막는 보안 필터링을 소개합니다. ' + self.cite
        self.assertEqual(self.send(draft), draft)

    def test_the_mask_placeholder_is_not_a_contact(self):
        draft = '문의처는 ' + gemini.CONTACT_MASK + ' 입니다. ' + self.cite
        self.assertEqual(self.send(draft), draft)

    def test_review_responses_keep_the_strict_check(self):
        with self.assertRaises(gemini.GeminiError):
            gemini._sensitive('개인정보', stage='response_safety', public=False, contacts=True)


def rendered(text):
    """The body of the one rendering used for pasting and for the Blogger draft, without its date line."""
    return publication.build('제목', text, []).html.split('<p>작성 기준일')[0]


class HeadingTests(unittest.TestCase):
    TEXT = '도입 문장입니다.\n\n## 첫째 사례\n\n본문 하나입니다.\n본문 둘입니다.\n## 둘째 사례\n마무리입니다.'

    def test_lines_without_a_heading_mark_become_escaped_paragraphs(self):
        self.assertEqual(rendered('가\n나\r\n다 <b>'), '<p>가</p><p>나</p><p>다 &lt;b&gt;</p>')
        self.assertEqual(rendered('##제목\n본문'), '<p>##제목</p><p>본문</p>')

    def test_heading_lines_become_h2_and_the_rest_stays_paragraphs(self):
        self.assertEqual(rendered(self.TEXT),
                         '<p>도입 문장입니다.</p><h2>첫째 사례</h2><p>본문 하나입니다.</p><p>본문 둘입니다.</p>'
                         '<h2>둘째 사례</h2><p>마무리입니다.</p>')

    def test_heading_text_is_escaped_and_html_is_never_interpreted(self):
        html = rendered('## <script>x</script> & 제목\n본문 <i>')
        self.assertEqual(html, '<h2>&lt;script&gt;x&lt;/script&gt; &amp; 제목</h2><p>본문 &lt;i&gt;</p>')
        self.assertNotIn('<script>', html)

    def test_crlf_headings_work(self):
        self.assertEqual(rendered('## 제목\r\n본문'), '<h2>제목</h2><p>본문</p>')

    def test_publication_copy_keeps_headings_and_numbers_citations(self):
        a = make_source('첫 자료', '기관 가', url='https://www.example.org/a', text=DRAFT)
        b = make_source('둘째 자료', '기관 나', url='https://www.example.org/b', text=DRAFT)
        draft = ('도입입니다.\n\n## 첫째 사례\n\n사실입니다. [자료 ID: ' + a['source_id'] + ']\n\n## 둘째 사례\n\n'
                 '또 다른 사실입니다. [자료 ID: ' + b['source_id'] + ']\n\n## 시사점\n\n연결 문장입니다.')
        copy = publication.build('제목', draft, [a, b])
        self.assertIn('<h2>첫째 사례</h2>', copy.html)
        self.assertIn('<h2>시사점</h2>', copy.html)
        self.assertNotIn('##', copy.html)
        self.assertIn('사실입니다. [1]', copy.text)
        self.assertIn('## 첫째 사례', copy.text)  # plain text keeps the readable marker
        self.assertEqual([number for number, _ in copy.sources], [1, 2])
        self.assertIn('[자료 ID:', draft)  # the draft itself is unchanged


class FinalReviewHeadingTests(unittest.TestCase):
    def test_local_review_and_summary_treat_headings_as_structure(self):
        source = make_source('공개 안내', '가상 기관', url='https://www.example.org/a', text=DRAFT)
        sentence = DRAFT.strip().split('\n')[0].strip()
        draft = '## 첫째 사례\n\n' + sentence + ' [자료 ID: ' + source['source_id'] + ']\n\n## 시사점\n\n연결 문장입니다.'
        review = review_claims(draft, [source], '제목')
        texts = [item['text'] for item in review['sentences']]
        self.assertIn('## 첫째 사례', texts)  # the heading line is intact and still part of the draft text
        summary = build_summary(review, title='제목', draft=draft, topic='가상', sources=[source])
        shown = [item['text'] for item in summary['attention']]
        self.assertFalse(any(text.startswith('## ') for text in shown))
        self.assertEqual(summary['sentences'], len(texts) - 2)
        self.assertEqual(summary['with_evidence'] + summary['without_evidence'], summary['sentences'])


if __name__ == '__main__':
    unittest.main()
