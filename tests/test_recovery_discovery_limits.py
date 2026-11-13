"""Bounded synthetic discovery and explicit refresh, never real user files."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from app_test_support import app_source
from recovery import RecoveryStore, RecoveryDiscoveryLimit, RecoveryError
from test_recovery_discovery import seed
from test_recovery_adapter import WORK_ID, OTHER_ID


class DiscoveryLimitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = RecoveryStore(self.root)

    def test_lock_files_do_not_consume_candidate_budget(self):
        seed(self.root)
        for index in range(12):
            (self.store.root / (str(index) + '.lock')).write_bytes(b'\0')
        self.assertEqual(len(self.store.discover(max_candidates=1).candidates), 1)
        seed(self.root, OTHER_ID)
        with self.assertRaises(RecoveryDiscoveryLimit) as error:
            self.store.discover(max_candidates=1)
        self.assertEqual(error.exception.reason, 'candidates')
        self.assertEqual(len(self.store.discover(max_candidates=2).candidates), 2)

    def test_total_entry_boundary_includes_non_candidates(self):
        seed(self.root)
        count = len(list(self.store.root.iterdir()))
        self.assertEqual(len(self.store.discover(max_entries=count).candidates), 1)
        with self.assertRaises(RecoveryDiscoveryLimit) as error:
            self.store.discover(max_entries=count - 1)
        self.assertEqual(error.exception.reason, 'entries')

    def test_aggregate_read_boundary_and_files_preserved(self):
        seed(self.root)
        seed(self.root, OTHER_ID)
        before = {p: p.read_bytes() for p in self.store.root.iterdir()}
        size = sum(len(data) for p, data in before.items() if p.suffix == '.json')
        self.assertEqual(len(self.store.discover(max_total_bytes=size).candidates), 2)
        with self.assertRaises(RecoveryDiscoveryLimit) as error:
            self.store.discover(max_total_bytes=size - 1)
        self.assertEqual(error.exception.reason, 'bytes')
        self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_explicit_refresh_updates_candidates_and_failure_blocks(self):
        app = AppTest.from_string(app_source(self.root)).run()
        self.assertFalse(app.exception)
        seed(self.root)
        next(b for b in app.button if b.label == '복구 후보 다시 확인').click().run()
        self.assertEqual(len(app.selectbox(key='recovery_candidate_selection').options), 1)
        seed(self.root, OTHER_ID)
        next(b for b in app.button if b.label == '복구 후보 다시 확인').click().run()
        self.assertEqual(len(app.selectbox(key='recovery_candidate_selection').options), 2)
        before = {p: p.read_bytes() for p in self.store.root.iterdir()}
        with patch.object(RecoveryStore, 'discover', side_effect=RecoveryDiscoveryLimit('candidates')), \
                patch.object(RecoveryStore, 'save') as save:
            next(b for b in app.button if b.label == '복구 후보 다시 확인').click().run()
            app.text_area(key='draft').set_value('가상 편집').run()
        save.assert_not_called()
        self.assertFalse(app.exception)
        self.assertFalse(app.session_state['recovery_discovery_clear'])
        self.assertTrue(any('후보 처리 한도' in w.value for w in app.warning))
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        next(b for b in app.button if b.label == '복구 후보 다시 확인').click().run()
        self.assertEqual(len(app.selectbox(key='recovery_candidate_selection').options), 2)
