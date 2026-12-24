"""화면 안내 문구가 실제 메뉴 이름·동작과 맞는지 확인한다. 외부 호출 없음(Tavily·Gemini·Blogger 모두 Mock)."""
import ast
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source, choose_mock_search
import check_summary
from claim_review import review_claims
import gemini_operating as gemini
from manual_sources import make_source
import tavily_free
import test_find_sources
from workspace_ui import PAGES

ROOT = Path(__file__).resolve().parents[1]
MOCK_NOTICE = 'Mock 자료 안내'
NO_RESULTS = '검색 자료가 없습니다'


class MenuNameTests(unittest.TestCase):
    def test_every_numbered_menu_name_quoted_in_a_message_exists(self):
        """메뉴 이름을 바꾸면 그 이름을 말하는 안내 문구도 함께 바뀌어야 한다."""
        quoted = set()
        for path in ROOT.glob('*.py'):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    quoted.update((path.name, name) for name in re.findall(r'"(\d\. [^"\n]+)"', node.value))
        self.assertIn(('work_topic.py', PAGES['home']), quoted)
        self.assertEqual({row for row in quoted if row[1] not in PAGES.values()}, set())


class SourcesScreenTests(unittest.TestCase):
    setUp = test_find_sources.FindSourcesAppTests.setUp
    open = test_find_sources.FindSourcesAppTests.open
    button = test_find_sources.FindSourcesAppTests.button
    click = test_find_sources.FindSourcesAppTests.click
    texts = test_find_sources.FindSourcesAppTests.texts

    def test_mock_notice_appears_only_while_mock_material_is_in_use(self):
        app = self.open()
        self.assertNotIn(MOCK_NOTICE, self.texts(app))
        choose_mock_search(app)
        self.assertIn(MOCK_NOTICE, self.texts(app))
        self.click(app, 'Mock 검색 실행')
        next(w for w in app.selectbox if w.label == '검색 공급자').select('tavily').run()
        self.assertTrue(app.session_state['sources'])
        self.assertIn(MOCK_NOTICE, self.texts(app))  # the Mock cards are still listed
        self.send.assert_not_called()

    def test_found_sources_are_not_reported_as_missing(self):
        app = self.open()
        self.assertIn(NO_RESULTS, self.texts(app))
        self.click(app, '자료 찾기')
        self.assertNotIn(NO_RESULTS, self.texts(app))
        self.assertIn('이 화면 맨 위 목록에 있습니다', self.texts(app))

    def test_the_first_search_of_a_month_points_to_the_button_that_creates_the_ledger(self):
        app = self.open()
        self.click(app, 'Tavily 검색 1회 승인')
        self.assertTrue(any('"자료 찾기"' in error.value for error in app.error))
        self.click(app, '자료 찾기')
        self.click(app, 'Tavily 검색 1회 승인')
        self.assertFalse(app.error)

    def test_a_real_result_card_sends_the_reader_to_where_collection_happens(self):
        tavily_free.ensure_ledger(self.root)
        app = self.open()
        self.click(app, 'Tavily 검색 1회 승인')
        self.click(app, 'Tavily 검색 실행')
        cards = [m.value for m in app.markdown if m.value.startswith('원문 수집:')]
        self.assertTrue(cards)
        for text in cards:
            self.assertIn('웹 원문 일괄 수집·등록', text)
            self.assertNotIn('미시도', text)
        self.assertIsNotNone(self.button(app, '웹 원문 일괄 수집·등록'))


class OtherScreenTests(unittest.TestCase):
    def test_blogger_screen_names_the_launcher_that_can_connect(self):
        with TemporaryDirectory() as folder:
            app = AppTest.from_string(app_source(folder, routed=True))
            app.session_state['workspace_page'] = 'blogger'
            app.run()
            self.assertFalse(app.exception)
        name = 'AI블로그-Gemini무료-Blogger초안-실행'
        self.assertTrue(any(name in item.value for item in app.info))
        self.assertIn('-Blogger', (ROOT / (name + '.cmd')).read_text(encoding='utf-8'))
        self.assertNotIn('-Blogger', (ROOT / 'AI블로그-Gemini무료-실행.cmd').read_text(encoding='utf-8'))

    def test_limit_box_gives_the_actual_reason_when_the_count_is_unavailable(self):
        with patch.dict('os.environ', {'GEMINI_FREE_ENABLE': '0'}):
            with self.assertRaises(gemini.GeminiError) as caught:
                gemini.quota_status()
            self.assertIn(str(caught.exception), gemini.limit_details()[-1])

    def test_title_mismatch_warning_uses_the_screen_name_of_the_value(self):
        source = make_source('가상 안내', '가상 기관', text='가상 지원금은 50만원입니다.')
        draft = '가상 지원금은 50만원입니다.'
        summary = check_summary.build(review_claims(draft, [source]), title='가상 지원금 100만원 안내', draft=draft)
        self.assertIn('제목과 본문의 수치·날짜가 다릅니다: 금액(원)', summary['quality_warnings'])


if __name__ == '__main__':
    unittest.main()
