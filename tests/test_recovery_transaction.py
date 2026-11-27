"""Interrupted session commits: synthetic mappings and temporary Streamlit work."""
import unittest
from unittest.mock import patch

from streamlit.runtime.scriptrunner_utils.exceptions import StopException, RerunException
from streamlit.runtime.scriptrunner_utils.script_requests import RerunData
from recovery_restore import (RESTORE_TRANSACTION, RestoreTransaction, RestoreRollbackError,
                              apply_session_patch, restore_incomplete, recover_interrupted_patch)
import test_recovery_restore as restore_tests


class TransactionTests(unittest.TestCase):
    def test_normal_completion_is_published_last(self):
        state = {'draft': 'old'}
        apply_session_patch(state, {'draft': 'new', 'approval': False}, [])
        self.assertEqual(state[RESTORE_TRANSACTION].phase, 'completed')
        self.assertFalse(restore_incomplete(state))
        self.assertEqual(state['draft'], 'new')

    def test_stop_and_rerun_propagate_and_next_run_rolls_back(self):
        for error in (StopException(), RerunException(RerunData())):
            with self.subTest(error=type(error).__name__):
                class InterruptOnce(dict):
                    fired = False
                    def __setitem__(self, key, value):
                        if key == 'approval' and not self.fired:
                            self.fired = True
                            raise error
                        super().__setitem__(key, value)
                state = InterruptOnce(draft='old', approval=True, editing_work=('manual',))
                with self.assertRaises(type(error)):
                    apply_session_patch(state, {'draft': 'new', 'approval': False}, ['editing_work'])
                self.assertEqual(state['draft'], 'new')
                self.assertTrue(restore_incomplete(state))
                self.assertEqual(state[RESTORE_TRANSACTION].phase, 'applying')
                self.assertTrue(recover_interrupted_patch(state))
                self.assertEqual(state['draft'], 'old')
                self.assertEqual(state['editing_work'], ('manual',))
                self.assertTrue(state['approval'])
                self.assertFalse(restore_incomplete(state))
                self.assertEqual(state[RESTORE_TRANSACTION].phase, 'rolled_back')

    def test_persistent_rollback_failure_latches_blocked(self):
        class Broken(dict):
            def __setitem__(self, key, value):
                if key == 'draft':
                    raise ValueError('synthetic persistent failure')
                super().__setitem__(key, value)
        state = Broken(draft='old', editing_work=('manual',))
        with self.assertRaises(RestoreRollbackError):
            apply_session_patch(state, {'draft': 'new'}, ['editing_work'])
        self.assertEqual(state[RESTORE_TRANSACTION].phase, 'blocked')
        self.assertFalse(recover_interrupted_patch(state))
        with self.assertRaises(RestoreRollbackError):
            apply_session_patch(state, {'draft': 'another'}, [])

    def test_interruption_during_rollback_remains_recoverable(self):
        class InterruptOnce(dict):
            fired = False
            def __setitem__(self, key, value):
                if key == 'draft' and not self.fired:
                    self.fired = True
                    raise StopException()
                super().__setitem__(key, value)
        state = InterruptOnce(draft='partial')
        state[RESTORE_TRANSACTION] = RestoreTransaction('applying', (('draft', True, 'old'),))
        with self.assertRaises(StopException):
            recover_interrupted_patch(state)
        self.assertEqual(state[RESTORE_TRANSACTION].phase, 'rolling_back')
        self.assertTrue(recover_interrupted_patch(state))
        self.assertEqual(state['draft'], 'old')

    def test_invalid_journal_is_blocked(self):
        state = {RESTORE_TRANSACTION: {'phase': 'completed'}}
        self.assertTrue(restore_incomplete(state))
        self.assertFalse(recover_interrupted_patch(state))


class TransactionUITests(unittest.TestCase):
    setUp = restore_tests.RestoreUITests.setUp
    click = restore_tests.RestoreUITests.click
    restore = restore_tests.RestoreUITests.restore

    def test_stop_mid_apply_then_next_run_restores_editor_before_widgets(self):
        from streamlit.runtime.state.session_state_proxy import SessionStateProxy
        setter = SessionStateProxy.__setitem__
        fired = False
        def stop_once(proxy, key, value):
            nonlocal fired
            if key == 'draft' and not fired:
                fired = True
                raise StopException()
            return setter(proxy, key, value)
        with patch.object(SessionStateProxy, '__setitem__', stop_once):
            self.restore()
        self.assertTrue(fired)
        self.assertTrue(restore_incomplete(self.app.session_state))
        with patch('recovery.RecoveryStore.save') as save:
            self.app.run()
        save.assert_not_called()
        self.assertFalse(self.app.exception)
        self.assertFalse(restore_incomplete(self.app.session_state))
        self.assertEqual(self.app.text_area(key='draft').value, self.old_draft)
        self.assertEqual(self.app.session_state['editing_work'], self.old_binding)
        self.assertEqual(self.original_path.read_bytes(), self.original_bytes)
        self.assertEqual(self.manual.read_bytes(), self.manual_bytes)

    def test_blocked_session_has_no_widgets_autosave_or_readiness_evaluation(self):
        self.app.session_state[RESTORE_TRANSACTION] = RestoreTransaction('blocked')
        with patch('recovery.RecoveryStore.save') as save, \
                patch('document_state.evidence_status') as readiness:
            self.app.run()
        save.assert_not_called()
        readiness.assert_not_called()
        self.assertFalse(self.app.exception)
        self.assertEqual(len(self.app.text_area), 0)
        self.assertEqual(len(self.app.checkbox), 0)
        self.assertEqual(len(self.app.button), 0)
        self.assertTrue(any('차단' in error.value for error in self.app.error))
        self.assertTrue(any('마지막 저장 이후 입력의 복구 여부' in error.value for error in self.app.error))
        self.assertEqual(self.original_path.read_bytes(), self.original_bytes)
        self.assertEqual(self.manual.read_bytes(), self.manual_bytes)

    def test_next_run_rollback_failure_stops_before_widgets(self):
        from streamlit.runtime.state.session_state_proxy import SessionStateProxy
        setter = SessionStateProxy.__setitem__
        self.app.session_state[RESTORE_TRANSACTION] = RestoreTransaction('applying', (('draft', True, self.old_draft),))
        def broken(proxy, key, value):
            if key == 'draft':
                raise ValueError('synthetic persistent failure')
            return setter(proxy, key, value)
        with patch.object(SessionStateProxy, '__setitem__', broken):
            self.app.run()
        self.assertEqual(self.app.session_state[RESTORE_TRANSACTION].phase, 'blocked')
        self.assertEqual(len(self.app.button), 0)
        self.assertEqual(self.manual.read_bytes(), self.manual_bytes)
