"""Real Streamlit reruns, synthetic work, temporary project directories only."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from app_test_support import app_source, button_errors, saved_work_fixture, without_file_autosave
from recovery import RecoveryStore, RecoveryConflict, RecoveryLimitError, RecoverySaveUncertain, Snapshot


class AutosaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        without_file_autosave(self)
        self.app = AppTest.from_string(app_source(self.root)).run()
        self.assertFalse(self.app.exception)

    def edit(self, text='가상 원고입니다.'):
        self.app.text_area(key='draft').set_value(text).run()
        self.assertFalse(self.app.exception)

    def context(self):
        return self.app.session_state['recovery_contexts'].active

    def path(self):
        return RecoveryStore(self.root).path_for(self.context().recovery_work_id)

    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def test_empty_session_does_not_touch_store(self):
        with patch.object(RecoveryStore, 'load', side_effect=AssertionError('no load')), \
                patch.object(RecoveryStore, 'save', side_effect=AssertionError('no save')):
            self.app.run()
        self.assertNotIn('recovery_contexts', self.app.session_state)
        self.assertFalse((self.root / 'data/private/recovery').exists())

    def test_first_save_checks_absence_then_updates_confirmed_token(self):
        original = RecoveryStore.load
        calls = []
        def load(store, work_id):
            calls.append(work_id)
            return original(store, work_id)
        with patch.object(RecoveryStore, 'load', load):
            self.edit()
        context = self.context()
        self.assertEqual(calls, [context.recovery_work_id])
        stored = RecoveryStore(self.root).load(context.recovery_work_id)
        self.assertEqual(context.expected_sha256, stored.sha256)
        self.assertEqual(stored.work['원고'], '가상 원고입니다.')
        self.assertEqual(stored.work['v0.2']['document_states']['work_id'], context.recovery_work_id)
        self.assertNotEqual(self.app.session_state['active_work_id'], context.recovery_work_id)

    def test_identical_rerun_does_not_replace_file(self):
        self.edit()
        path = self.path()
        before = (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino, self.context())
        with patch('recovery.atomic_write', side_effect=AssertionError('must not rewrite')):
            self.app.run()
        self.assertFalse(self.app.exception)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino, self.context()), before)
        self.assertEqual(self.context().phase, 'ready')

    def test_edit_updates_same_snapshot_and_fixed_creation_time(self):
        self.edit()
        first = self.context()
        path = self.path()
        self.edit('가상 수정 원고입니다.')
        second = self.context()
        self.assertEqual(first.recovery_work_id, second.recovery_work_id)
        self.assertEqual(first.created_at, second.created_at)
        self.assertNotEqual(first.expected_sha256, second.expected_sha256)
        self.assertEqual(RecoveryStore(self.root).load(second.recovery_work_id).work['원고'], '가상 수정 원고입니다.')
        self.assertTrue(path.exists())

    def test_existing_candidate_blocks_save_without_token(self):
        from recovery_context import Contexts, activate
        from recovery_adapter import build_recovery_work
        from test_recovery_adapter import inputs
        args = inputs()
        store = RecoveryStore(self.root)
        candidate = store.save(build_recovery_work(**args), expected_sha256=None)
        path = store.path_for(args['recovery_work_id'])
        before = path.read_bytes()
        self.app.session_state['recovery_contexts'] = activate(
            Contexts(), recovery_work_id=args['recovery_work_id'], created_at=args['created_at'],
            source_key='new:' + self.app.session_state['active_work_id'], has_content=True)
        with patch.object(RecoveryStore, 'save') as save:
            self.edit()
            self.app.run()
        save.assert_not_called()
        self.assertEqual(self.context().phase, 'candidate')
        self.assertEqual(self.context().expected_sha256, candidate.sha256)
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(any('기존 복구 스냅샷' in w.value for w in self.app.warning))

    def test_manual_load_disables_autosave_even_after_edit(self):
        filename, data = saved_work_fixture()
        (self.root / 'data').mkdir(exist_ok=True)
        path = self.root / 'data' / filename
        path.write_bytes(data)
        self.app.run()
        self.app.selectbox(key='selected_file').select(filename).run()
        with patch.object(RecoveryStore, 'load') as load, patch.object(RecoveryStore, 'save') as save:
            self.click('불러오기')
            self.edit('불러온 가상 작업 수정')
            self.app.run()
        load.assert_not_called()
        save.assert_not_called()
        self.assertEqual(path.read_bytes(), data)

    def test_a_b_a_keeps_hashes_separate(self):
        self.edit()
        a = self.context()
        source_a = self.app.session_state['active_work_id']
        book_a = deepcopy(self.app.session_state['document_states'])
        # Edit and save in one interaction, so A's snapshot differs from the saved file
        # and is kept; B's context starts with the first edit after the save.
        self.app.text_area(key='draft').set_value('B로 저장할 가상 원고입니다.')
        self.click('새 작업 저장')
        self.edit('B에서 이어서 쓴 가상 원고입니다.')
        b = self.context()
        self.assertNotEqual(a.recovery_work_id, b.recovery_work_id)
        self.assertEqual(len(self.app.session_state['recovery_contexts'].entries), 2)
        # Controlled source switch simulates returning to the original session work.
        self.app.session_state['active_work_id'] = source_a
        self.app.session_state['document_states'] = book_a
        self.app.text_area(key='draft').set_value('가상 원고입니다.')
        self.app.run()
        self.assertFalse(self.app.exception)
        returned = self.context()
        self.assertEqual(returned.recovery_work_id, a.recovery_work_id)
        self.assertEqual(returned.expected_sha256, a.expected_sha256)
        self.assertEqual(returned.created_at, a.created_at)

    def test_three_errors_latch_and_manual_save_still_works(self):
        for error in (RecoveryConflict('synthetic'), RecoveryLimitError('synthetic'),
                      RecoverySaveUncertain('b' * 64)):
            with self.subTest(error=type(error).__name__):
                # Each case is a fresh startup without another session's candidates.
                case_tmp = tempfile.TemporaryDirectory()
                self.addCleanup(case_tmp.cleanup)
                self.root = Path(case_tmp.name)
                self.app = AppTest.from_string(app_source(self.root)).run()
                self.edit('가상 저장 기준 원고')
                previous = self.context()
                path = self.path()
                before = path.read_bytes()
                with patch.object(RecoveryStore, 'save', side_effect=error) as save:
                    self.edit('가상 오류 발생 수정 원고')
                    self.assertEqual(self.context().phase, 'paused')
                    self.app.run()
                    self.assertEqual(save.call_count, 1)
                    self.assertFalse(self.app.exception)
                    self.assertFalse(button_errors(self.app))
                    self.assertEqual(path.read_bytes(), before)
                    if isinstance(error, RecoverySaveUncertain):
                        from recovery_context import UNKNOWN_HASH
                        self.assertIs(self.context().expected_sha256, UNKNOWN_HASH)
                    else:
                        self.assertEqual(self.context().expected_sha256, previous.expected_sha256)
                self.click('새 작업 저장')
                self.assertFalse(button_errors(self.app))
                self.assertTrue(list((self.root / 'data').glob('blog_*.json')))

    def test_inspection_error_does_not_become_first_creation(self):
        with patch.object(RecoveryStore, 'load', side_effect=RecoveryConflict('synthetic')) as load, \
                patch.object(RecoveryStore, 'save') as save:
            self.edit()
            self.app.run()
        self.assertEqual(load.call_count, 1)
        save.assert_not_called()
        self.assertEqual(self.context().phase, 'paused')
