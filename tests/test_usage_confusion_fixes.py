"""2026-12-12 사용 중 혼란 수정: 동작·결과 기준 테스트. 외부 호출 없음(Gemini·Tavily·웹 수집 모두 Mock)."""
from datetime import datetime, timezone
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import gemini_operating as gemini
import gemini_usage as usage
from test_gemini_operating import response
import test_simplify_1 as simplify_tests
from test_simplify_1 import row

SimplifyAppBase = simplify_tests.SimplifyAppBase
import test_web_import as web_tests
from test_web_import import URL


class _TavilyScreen(unittest.TestCase):
    setUp = web_tests.TavilyWebImportUITests.setUp
    click = web_tests.TavilyWebImportUITests.click
    search = web_tests.TavilyWebImportUITests.search

SEOUL = ZoneInfo('Asia/Seoul')


class ChooseUrlFillsVisibleBoxTests(_TavilyScreen):
    def test_choose_puts_url_in_batch_box_with_notice_and_fetches_nothing(self):
        next(w for w in self.app.selectbox if w.label == '검색 공급자').select('tavily').run()
        with patch('web_import.get_document_fetcher') as factory, patch('web_batch.collect_batch') as fetch:
            self.search()
            self.click('원문 수집 URL로 선택')
            factory.assert_not_called()
            fetch.assert_not_called()
        self.assertEqual(self.app.text_area(key='web_batch_urls').value, URL)
        self.assertTrue(any('URL 칸에 넣었습니다' in box.value for box in self.app.success))
        self.assertFalse(self.app.session_state.get('manual_sources', []))
        self.click('원문 수집 URL로 선택')  # 두 번 눌러도 한 줄만
        self.assertEqual(self.app.text_area(key='web_batch_urls').value, URL)


class GenerationHintTests(SimplifyAppBase):
    def test_no_registered_source_tells_where_to_register(self):
        app = self.start([])
        self.assertFalse(app.exception)
        self.assertTrue(any('선택 자료 수집' in w.value and '자료 모으기' in w.value for w in app.warning))

    def test_same_request_again_is_explained_and_not_sendable(self):
        source = row('가상 공개 안내')
        draft = '가상 정책을 안내합니다. [자료 ID: ' + source['source_id'] + ']'
        with patch('gemini_operating.post_gemini', return_value=response(
                dict(draft=draft, source_ids=[source['source_id']]))) as post:
            app = self.start([source])
            self.button(app, '동의하고 원고 생성').click().run()
            post.assert_called_once()
            self.button(app, 'AI 원고 생성 요청 다시 준비').click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any(w.value == gemini.SAME_REQUEST for w in app.warning))
            self.assertTrue(self.button(app, '동의하고 원고 생성').disabled)
            post.assert_called_once()

    def test_limit_box_shows_real_output_limit_and_today_count(self):
        app = self.start([row('가상 공개 안내')])
        box = next(e for e in app.expander if e.label == '생성 한도·설정 상세')
        text = ' '.join(t.value for t in box.text)
        self.assertIn('4,096토큰', text)
        self.assertNotIn('2,000토큰', text)
        self.assertIn('오늘 0/10건', text)
        self.assertIn('한국시간', text)


class ResetTimeTests(unittest.TestCase):
    def test_reset_is_5pm_seoul_in_winter_and_4pm_in_summer(self):
        winter = usage.next_reset(datetime(2026, 12, 12, 4, 25, tzinfo=timezone.utc)).astimezone(SEOUL)
        self.assertEqual((winter.month, winter.day, winter.hour), (12, 12, 17))
        after = usage.next_reset(datetime(2026, 12, 12, 8, 1, tzinfo=timezone.utc)).astimezone(SEOUL)
        self.assertEqual((after.day, after.hour), (13, 17))
        summer = usage.next_reset(datetime(2026, 7, 1, 0, 0, tzinfo=timezone.utc)).astimezone(SEOUL)
        self.assertEqual(summer.hour, 16)
