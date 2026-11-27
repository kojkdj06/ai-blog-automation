import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from search_budget import ApprovalError, BUDGET_SQL, BudgetError, CreditLedger
from tavily_provider import TavilyError, TavilyProvider, approval_binding, search_payload


PERIOD = '2026-11'
TOPIC = '가상 공고'
WORK = 'work-a'
KEY = 'synthetic-only'
SUCCESS = {'results': [], 'usage': {'credits': 1}}
BINDING = approval_binding(search_payload(TOPIC), WORK, KEY)


class TavilyApprovalTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / 'credits.sqlite3'
        self.ledger = CreditLedger.initialize(self.path, PERIOD, 100, used=5, reserved=2)
        self.enterContext(patch.dict(os.environ, {'TAVILY_API_KEY': KEY}))
        self.send = Mock(return_value=SUCCESS)

    def provider(self):
        return TavilyProvider(enabled=True, ledger=CreditLedger(self.path, PERIOD), transport=self.send)

    def approve(self, topic=TOPIC, work=WORK):
        token = str(uuid4())
        self.provider().approve(topic, work_id=work, approval_id=token)
        return token

    def search(self, token, topic=TOPIC, work=WORK):
        return self.provider().search(topic, work_id=work, approval_id=token)

    def expect(self, used, reserved, calls):
        self.assertEqual(self.ledger.stats(), dict(free_total=100, used_credits=used,
                                                   reserved_credits=reserved, call_attempts=calls))

    def test_approval_required_and_three_events_send_only_once_then_new_approval(self):
        for token in (None, 'unknown'):
            with self.assertRaises(ApprovalError):
                self.search(token)
        self.send.assert_not_called()
        token = self.approve()
        self.expect(5, 2, 0)
        self.search(token)
        for _ in range(2):
            with self.assertRaisesRegex(ApprovalError, '중복'):
                self.search(token)
        self.send.assert_called_once()
        self.expect(6, 2, 1)
        self.search(self.approve())
        self.assertEqual(self.send.call_count, 2)
        self.expect(7, 2, 2)

    def test_approval_rejects_changed_topic_work_options_key_and_month(self):
        token = self.approve()
        for topic, work in ((TOPIC + ' 변경', WORK), (TOPIC, 'work-b')):
            with self.assertRaises(ApprovalError):
                self.search(token, topic, work)
        with patch('tavily_provider.search_payload', return_value=dict(search_payload(TOPIC), max_results=3)):
            with self.assertRaises(ApprovalError):
                self.search(token)
        with patch.dict(os.environ, {'TAVILY_API_KEY': 'different-synthetic'}):
            with self.assertRaises(ApprovalError):
                self.search(token)
        with self.assertRaises(BudgetError):
            CreditLedger(self.path, '2026-12').reserve(1, approval_id=token, binding=BINDING)
        self.send.assert_not_called()
        self.expect(5, 2, 0)

    def test_timeout_and_new_provider_never_reuse_consumed_approval(self):
        token = self.approve()
        self.send.side_effect = TimeoutError
        with self.assertRaises(TavilyError):
            self.search(token)
        with self.assertRaises(ApprovalError):
            self.search(token)
        self.send.assert_called_once()
        self.expect(5, 3, 1)

    def test_duplicate_and_unknown_settlement_preserve_other_attempt_and_legacy_reservations(self):
        token_a, token_b = self.approve(), self.approve()
        a = self.ledger.reserve(1, approval_id=token_a, binding=BINDING)
        b = self.ledger.reserve(1, approval_id=token_b, binding=BINDING)
        self.assertNotEqual(a, b)
        with self.assertRaises(BudgetError):
            CreditLedger(self.path, '2026-12').settle(b, 1, approval_id=token_b)
        self.ledger.settle(a, 1, approval_id=token_a)
        for attempt in (a, b, 'unknown'):
            with self.assertRaises(BudgetError):
                self.ledger.settle(attempt, 1, approval_id=token_a)
        self.expect(6, 3, 2)
        self.ledger.settle(b, 1, approval_id=token_b)
        self.expect(7, 2, 2)

    def test_duplicate_approval_event_cannot_reissue_pending_or_consumed_token(self):
        token = self.approve()
        for consumed in (False, True):
            if consumed:
                self.search(token)
            with self.assertRaises(ApprovalError):
                self.provider().approve(TOPIC, work_id=WORK, approval_id=token)
        self.send.assert_called_once()

    def legacy(self):
        path = self.root / 'legacy.sqlite3'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(BUDGET_SQL)
            db.execute('INSERT INTO budget VALUES(?,?,?,?,?,?)', (PERIOD, 100, 5, 2, 7, 0))
        return CreditLedger(path, PERIOD)

    def legacy_state(self, ledger):
        with closing(sqlite3.connect(ledger.path)) as db, db:
            tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            rows = db.execute('SELECT * FROM budget').fetchall()
            attempts = (db.execute('SELECT COUNT(*) FROM tavily_attempts_v1').fetchone()[0]
                        if ('tavily_attempts_v1',) in tables else None)
        return rows, attempts

    def test_migration_does_not_reconstruct_legacy_attempts_and_preserves_halt(self):
        ledger = self.legacy()
        with closing(sqlite3.connect(ledger.path)) as db, db:
            db.execute('UPDATE budget SET halted=1')
        rows, _ = self.legacy_state(ledger)
        with self.assertRaisesRegex(BudgetError, '마이그레이션'):
            ledger.issue('id', 'binding')
        ledger.migrate()
        ledger.migrate()
        self.assertEqual(self.legacy_state(ledger), (rows, 0))
        ledger.issue('id', 'binding')
        with self.assertRaises(BudgetError):
            ledger.reserve(1, approval_id='id', binding='binding')
        self.assertEqual(self.legacy_state(ledger)[0], rows)

    def test_new_settlement_on_migrated_ledger_does_not_release_historical_credits(self):
        ledger = self.legacy()
        ledger.migrate()
        ledger.issue('new',BINDING)
        attempt = ledger.reserve(1, approval_id='new', binding=BINDING)
        ledger.settle(attempt, 1, approval_id='new')
        self.assertEqual(self.legacy_state(ledger), ([(PERIOD, 100, 6, 2, 8, 0)], 1))

    def test_migration_failure_after_ddl_rolls_back(self):
        ledger = self.legacy()
        before = self.legacy_state(ledger)
        with patch.object(ledger, '_attempts_present', side_effect=(False, BudgetError('injected failure'))):
            with self.assertRaises(BudgetError):
                ledger.migrate()
        self.assertEqual(self.legacy_state(ledger), before)
        ledger.migrate()
        self.assertEqual(self.legacy_state(ledger), (before[0], 0))

    def child(self, script, *args):
        project = Path(__file__).resolve().parents[1]
        # Safe-path mode excludes cwd for -c even when cwd is the checkout.
        bootstrap = f'import sys; sys.path.insert(0, {str(project)!r})\n'
        return subprocess.Popen([sys.executable, '-B', '-c', bootstrap + script, *map(str, args)],
                                cwd=project, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding='utf-8', errors='replace')

    def collected(self, process):
        try:
            stdout, stderr = process.communicate(timeout=15)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        self.assertEqual(process.returncode, 0, stderr)
        return stdout.strip()

    def test_migration_interruption_after_ddl_rolls_back(self):
        ledger = self.legacy()
        before = self.legacy_state(ledger)
        proc = self.child("""
import os, sys
from pathlib import Path
import search_budget
assert Path(search_budget.__file__).resolve() == Path.cwd() / "search_budget.py"
from search_budget import CreditLedger
class Interrupted(CreditLedger):
    def _attempts_present(self, db):
        found = super()._attempts_present(db)
        if found:
            os._exit(0)
        return found
Interrupted(*sys.argv[1:]).migrate()
raise AssertionError('migration did not reach the interruption')
""", ledger.path, PERIOD)
        self.collected(proc)
        self.assertEqual(self.legacy_state(ledger), before)

    def test_process_exit_after_commit_before_post_blocks_replay(self):
        token = self.approve()
        proc = self.child("""
import os, sys
from search_budget import CreditLedger
path, period, token, binding = sys.argv[1:]
CreditLedger(path, period).reserve(1, approval_id=token, binding=binding)
os._exit(0)
""", self.path, PERIOD, token, BINDING)
        self.collected(proc)
        with self.assertRaises(ApprovalError):
            self.search(token)
        self.send.assert_not_called()
        self.expect(5, 3, 1)

    def test_independent_processes_race_same_approval(self):
        token = self.approve()
        script = """
import sys, time
from pathlib import Path
from search_budget import ApprovalError, CreditLedger
from tavily_provider import TavilyProvider
path, period, token, topic, work, ready, gate = sys.argv[1:]
def fake(*args):
    print('POST', flush=True)
    return {'results':[], 'usage':{'credits':1}}
Path(ready).touch()
deadline = time.monotonic() + 10
while not Path(gate).exists():
    if time.monotonic() >= deadline:
        raise RuntimeError('gate timed out')
    time.sleep(.01)
try:
    TavilyProvider(enabled=True, ledger=CreditLedger(path, period), transport=fake).search(
        topic, work_id=work, approval_id=token)
except ApprovalError:
    print('blocked', flush=True)
"""
        gate = self.root / 'start'
        markers = [self.root / f'ready-{i}' for i in range(2)]
        procs = [self.child(script, self.path, PERIOD, token, TOPIC, WORK, marker, gate)
                 for marker in markers]
        try:
            deadline = time.monotonic() + 10
            while not all(marker.exists() for marker in markers):
                for proc in procs:
                    if proc.poll() is not None:
                        self.collected(proc)
                        self.fail('Tavily worker exited before the start gate')
                self.assertLess(time.monotonic(), deadline, 'Tavily workers did not become ready')
                time.sleep(.01)
            gate.touch()
            self.assertCountEqual([self.collected(proc) for proc in procs], ['POST', 'blocked'])
        finally:
            for proc in procs:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate()
        self.expect(6, 2, 1)

    def test_ui_single_explicit_approval_multiple_clicks_rerun_and_fresh_approval(self):
        provider = self.provider()
        with patch('research.get_search_provider', return_value=provider):
            app = AppTest.from_string(app_source(self.root, routed=True))
            app.session_state['topic'] = TOPIC
            app.run()
            app.sidebar.radio(key='workspace_page').set_value('sources').run()
            next(w for w in app.selectbox if w.label == '검색 공급자').select('tavily').run()

            def click(label):
                next(w for w in app.button if w.label == label).click().run()
                self.assertFalse(app.exception)

            click('Tavily 검색 실행')
            self.send.assert_not_called()
            click('Tavily 검색 1회 승인')
            self.send.assert_not_called()
            app.sidebar.radio(key='workspace_page').set_value('home').run()
            for value in (TOPIC + ' 변경', TOPIC):
                next(w for w in app.text_input if w.key and w.key.endswith('_topic')).set_value(value).run()
            app.sidebar.radio(key='workspace_page').set_value('sources').run()
            click('Tavily 검색 실행')
            self.send.assert_not_called()
            click('Tavily 검색 1회 승인')
            for _ in range(3):
                click('Tavily 검색 실행')
            app.run()
            self.send.assert_called_once()
            self.assertTrue(any('중복 차단' in item.value for item in app.error))
            click('Tavily 검색 1회 승인')
            click('Tavily 검색 실행')
            self.assertEqual(self.send.call_count, 2)
