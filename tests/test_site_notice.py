"""Site notices and body shortage at web collection (site_notice, web_batch.clean_text, default selection).

Offline: fixed HTML files under tests/fixtures, a fake collector and a socket guard. Nothing is sent.
"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import gemini_operating as gemini
from html_extraction import extract_html
from manual_sources import make_source, validate_sources
import site_notice
from test_simplify_2 import NoNetworkMixin
import test_simplify_2 as collection_base
import web_batch

FIXTURES = Path(__file__).parent / 'fixtures'
LAW_URL = 'https://www.law.go.kr/admRulLsInfoP.do?admRulSeq=1'
PRESS_URL = 'https://www.example.go.kr/press/1'
NOTICE = '신구법 비교는 시스템으로 자동 생성한 것으로 참고용으로만'


def fixture(name):
    return (FIXTURES / name).read_bytes()


LAW = fixture('site_notice_law_center.html')
PRESS = fixture('site_notice_press_release.html')


class NoticeRuleTests(unittest.TestCase):
    def test_site_notices_are_recognized(self):
        for text in ('국가법령정보센터에서 제공하는 신구법 비교는 시스템으로 자동 생성한 것으로 참고용으로만 이용하시기 바라며, '
                     '정확한 개정내용의 확인은 제·개정이유(제·개정문) 또는 관보를 확인해 주세요.',
                     '이 페이지에서 제공하는 정보에 대해 만족하십니까?',
                     '콘텐츠 담당부서: 가상부 청년정책과',
                     '최종 수정일: 2026-11-20',
                     '본 사이트는 크롬 브라우저에 최적화되어 있습니다.',
                     '자동 번역된 내용은 원문과 차이가 있을 수 있습니다.'):
            self.assertTrue(site_notice.is_site_notice(text), text)

    def test_topic_sentences_are_kept(self):
        for text in ('가상부는 2027년부터 청년 디지털 역량 지원사업의 대상을 만 19세부터 34세까지로 넓힌다고 밝혔다.',
                     '개정 법령의 시행일은 관보 게재일을 기준으로 정해진다.',
                     '이 가이드라인은 참고 자료로 활용될 예정이다.',
                     '', '닫기'):
            self.assertFalse(site_notice.is_site_notice(text), text)

    def test_long_paragraph_mentioning_a_notice_phrase_is_body_text(self):
        long = ('위원회는 자동 생성 문서를 참고용으로만 이용하라는 안내를 공공기관 누리집에 일괄 적용하도록 권고했다. ' * 4).strip()
        self.assertGreater(len(long), site_notice.MAX_NOTICE_CHARS)
        self.assertFalse(site_notice.is_site_notice(long))


class FixturePageTests(unittest.TestCase):
    def test_law_center_page_loses_the_popup_notice_and_is_body_short(self):
        extracted = extract_html(LAW)
        self.assertIn(NOTICE, extracted.text)  # the original text keeps it (archive and hashes unchanged)
        title = web_batch.site_title(extracted.title)
        cleaned = web_batch.clean_text(title, extracted.text)
        self.assertTrue(cleaned)
        self.assertNotIn(NOTICE, cleaned)
        self.assertTrue(site_notice.body_short(cleaned))
        row = make_source(title, '국가법령정보센터', url=LAW_URL, text=extracted.text, clean_text=cleaned)
        validate_sources([row])  # trimmed copy is still made of original lines only
        self.assertTrue(site_notice.row_body_short(row))

    def test_normal_press_release_is_not_body_short_and_keeps_its_body(self):
        extracted = extract_html(PRESS)
        title = web_batch.site_title(extracted.title)
        cleaned = web_batch.clean_text(title, extracted.text)
        self.assertFalse(site_notice.body_short(cleaned))
        for sentence in ('지원 인원은 올해 1만 명에서 내년 1만 5천 명으로 늘어난다.', '훈련장려금 월 20만 원이 지급된다.',
                         '신청은 2027년 1월 5일부터 2월 13일까지 온라인으로 받는다.'):
            self.assertIn(sentence, cleaned)
        self.assertNotIn('만족하십니까', cleaned)
        self.assertNotIn('콘텐츠 담당부서', cleaned)
        validate_sources([make_source(title, '가상부', url=PRESS_URL, text=extracted.text, clean_text=cleaned)])

    def test_title_line_is_never_dropped_as_a_notice(self):
        text = '참고용으로만 이용하시기 바랍니다\n\n' + ('본문 문장입니다. ' * 40).strip()
        cleaned = web_batch.clean_text('참고용으로만 이용하시기 바랍니다', text)
        self.assertEqual(cleaned, '')  # title kept, nothing else to drop: no trimmed copy


class CollectionTests(NoNetworkMixin, unittest.TestCase):
    # The offline collector of test_simplify_2 (socket guard, fake preview, temporary root).
    setUp = collection_base.BatchCollectionTests.setUp
    preview = collection_base.BatchCollectionTests.preview
    fake = collection_base.BatchCollectionTests.fake

    def test_table_marks_body_short_page_and_counts_dropped_notices(self):
        self.pages = {LAW_URL: LAW, PRESS_URL: PRESS}
        items, rows = web_batch.collect_batch([LAW_URL, PRESS_URL], self.root, collect=self.fake)
        self.assertEqual([item['status'] for item in items], [web_batch.SHORT_STATUS, '등록(미검증)'])
        self.assertIn('원고 생성 자동 선택에서 빠집니다', items[0]['reason'])
        self.assertIn('사이트 안내 문구 1개 문단', items[0]['reason'])
        self.assertNotIn('본문이 거의 없습니다', items[1]['reason'])
        self.assertIn('사이트 안내 문구 2개 문단', items[1]['reason'])
        self.assertEqual(len(rows), 2)  # both registered: the short page is not refused
        validate_sources(rows)
        self.assertIn(NOTICE, rows[0]['text'])
        self.assertNotIn(NOTICE, rows[0]['clean_text'])
        shown = web_batch.table(items)
        self.assertEqual(shown[0]['결과'], web_batch.SHORT_STATUS)


class DefaultSelectionTests(NoNetworkMixin, unittest.TestCase):
    def setUp(self):
        self.block_network()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('gemini_operating.check_web_provenance', return_value={'status': 'unchanged'}))

    def row(self, raw, url, source_id):
        extracted = extract_html(raw)
        title = web_batch.site_title(extracted.title)
        row = make_source(title, '기관', url=url, text=extracted.text,
                          clean_text=web_batch.clean_text(title, extracted.text))
        row['source_id'] = source_id
        return row

    def test_body_short_row_is_left_out_of_the_automatic_selection_only(self):
        law = self.row(LAW, LAW_URL, 'source-law')
        press = self.row(PRESS, PRESS_URL, 'source-press')
        self.assertEqual(gemini.default_generation_sources([law, press], root=self.root), ['source-press'])
        # The user can still choose it by hand: the send preparation does not refuse a short source.
        gemini.prepare_generation('가상 주제', '', [law], root=self.root)

    def test_row_without_trimmed_copy_uses_its_text(self):
        body = ('가상부는 청년 디지털 역량 지원사업의 대상을 넓힌다고 밝혔다. ' * 10).strip()
        row = make_source('가상 자료', '기관', url=PRESS_URL, text=body)
        row['source_id'] = 'source-plain'
        self.assertNotIn('clean_text', row)
        self.assertEqual(gemini.default_generation_sources([row], root=self.root), ['source-plain'])
        short = make_source('가상 자료', '기관', url=LAW_URL, text='메뉴\n\n닫기\n\n짧은 안내 한 줄입니다.')
        short['source_id'] = 'source-short'
        self.assertEqual(gemini.default_generation_sources([short], root=self.root), [])


if __name__ == '__main__':
    unittest.main()
