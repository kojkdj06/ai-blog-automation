"""Tavily is the screen default, but the cost guards stay exactly as before.

- Opening the screen or (re)selecting Tavily sends nothing and reserves nothing.
- One approval = at most one POST; no approval = no POST.
- Missing key / unconfirmed free plan still blocks with a reason, without network.
- Mock stays available only under the folded "시험용(고급)" box.
All provider calls use a fake transport; real sockets/HTTP are patched to fail.
"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source, choose_mock_search
from guide_ui import STEPS
from search_budget import CreditLedger
from tavily_provider import TavilyProvider

PERIOD = '2026-11'
TOPIC = '가상 공고'
KEY = 'synthetic-only'
SUCCESS = {'results': [], 'usage': {'credits': 1}}


class TavilyDefaultProviderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / 'credits.sqlite3'
        self.ledger = CreditLedger.initialize(self.path, PERIOD, 100, used=5, reserved=0)
        self.send = Mock(return_value=SUCCESS)
        self.enterContext(patch('socket.create_connection', side_effect=AssertionError('network forbidden')))
        self.enterContext(patch('urllib.request.urlopen', side_effect=AssertionError('HTTP forbidden')))

    def open_sources(self, provider, env):
        self.enterContext(patch.dict(os.environ))  # restored after the test
        for name in ('TAVILY_API_KEY', 'TAVILY_FREE_CONFIRMED_PERIOD', 'TAVILY_FREE_KEY_SHA256'):
            os.environ.pop(name, None)
        os.environ.update(env)
        if provider is not None:
            self.enterContext(patch('research.get_search_provider', return_value=provider))
        app = AppTest.from_string(app_source(self.root, routed=True))
        app.session_state['topic'] = TOPIC
        app.run()
        app.sidebar.radio(key='workspace_page').set_value('sources').run()
        self.assertFalse(app.exception)
        return app

    def provider(self, transport=True):
        return TavilyProvider(enabled=True, ledger=CreditLedger(self.path, PERIOD),
                              transport=self.send if transport else None)

    def click(self, app, label):
        next(w for w in app.button if w.label == label).click().run()
        self.assertFalse(app.exception)

    def stats(self, used, reserved, calls):
        self.assertEqual(self.ledger.stats(), dict(free_total=100, used_credits=used,
                                                   reserved_credits=reserved, call_attempts=calls))

    def test_default_is_tavily_and_opening_or_reselecting_sends_nothing(self):
        app = self.open_sources(self.provider(), {'TAVILY_API_KEY': KEY})
        box = next(w for w in app.selectbox if w.label == '검색 공급자')
        self.assertEqual(box.value, 'tavily')
        self.assertIn('Mock (시험용 · 외부 호출 없음)', box.options)
        folded = next(e for e in app.expander if '시험용(고급)' in e.label)
        self.assertTrue(any(w.label == '검색 공급자' for w in folded.selectbox))
        labels = {w.label for w in app.button}
        self.assertIn('Tavily 검색 1회 승인', labels)
        self.assertNotIn('Mock 검색 실행', labels)
        self.assertTrue(any('예상 1크레딧' in c.value for c in app.caption))
        for _ in range(3):
            app.run()
        box.select('tavily').run()
        app.sidebar.radio(key='workspace_page').set_value('home').run()
        app.sidebar.radio(key='workspace_page').set_value('sources').run()
        self.assertFalse(app.exception)
        self.send.assert_not_called()
        self.stats(5, 0, 0)

    def test_default_still_needs_one_approval_per_call(self):
        app = self.open_sources(self.provider(), {'TAVILY_API_KEY': KEY})
        self.click(app, 'Tavily 검색 실행')
        self.send.assert_not_called()
        self.assertTrue(any('승인' in e.value for e in app.error))
        self.click(app, 'Tavily 검색 1회 승인')
        self.send.assert_not_called()
        for _ in range(3):
            self.click(app, 'Tavily 검색 실행')
        self.send.assert_called_once()
        self.stats(6, 0, 1)

    def test_missing_key_or_unconfirmed_free_plan_blocks_with_reason(self):
        app = self.open_sources(self.provider(), {})
        self.click(app, 'Tavily 검색 1회 승인')
        self.assertTrue(any('TAVILY_API_KEY' in e.value for e in app.error))
        self.click(app, 'Tavily 검색 실행')
        self.send.assert_not_called()
        # No fake transport: the real path must stop at the free-plan check, before any socket.
        app = self.open_sources(self.provider(transport=False), {'TAVILY_API_KEY': KEY})
        self.click(app, 'Tavily 검색 1회 승인')
        self.assertTrue(any('무료 플랜' in e.value for e in app.error))
        self.click(app, 'Tavily 검색 실행')
        self.stats(5, 0, 0)

    def test_mock_stays_available_from_test_only_box_without_network(self):
        tavily = Mock()
        app = self.open_sources(None, {'TAVILY_API_KEY': KEY})  # real provider lookup, network patched
        self.enterContext(patch('tavily_provider.TavilyProvider.from_environment', tavily))
        choose_mock_search(app)
        self.click(app, 'Mock 검색 실행')
        self.assertTrue(app.session_state['sources'])
        tavily.assert_not_called()
        self.send.assert_not_called()
        self.stats(5, 0, 0)

    def test_guide_describes_new_default(self):
        text = ' '.join(line for page, _, lines in STEPS if page == 'sources' for line in lines)
        self.assertNotIn('Mock (기본)', text)
        self.assertIn('처음부터 Tavily', text)
        self.assertIn('1회 승인', text)
        self.assertIn('시험용(고급)', text)


if __name__ == '__main__':
    unittest.main()
