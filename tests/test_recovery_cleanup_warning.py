"""Work-local sticky cleanup notifications; no real data."""
from dataclasses import replace
import unittest
from unittest.mock import patch
from recovery import RecoveryConflict, RecoveryLimitError, RecoverySaveUncertain, RecoveryStore
from recovery_context import (acknowledge_cleanup_warning, activate, save_succeeded,
                              save_failed, can_save)
from test_recovery_context import ready, snapshot, identity, B
import test_recovery_autosave as autosave_tests


class CleanupWarningTests(unittest.TestCase):
    def test_sticky_through_noop_and_changed_success_and_ack(self):
        state = save_succeeded(ready(), snapshot(cleanup_warning=True))
        for result in (snapshot(changed=False), snapshot(changed=True)):
            state = save_succeeded(state, result)
            self.assertTrue(state.active.cleanup_warning_pending)
        before = state.active
        acknowledged = acknowledge_cleanup_warning(state, before.recovery_work_id)
        self.assertFalse(acknowledged.active.cleanup_warning_pending)
        self.assertEqual(acknowledged.active.expected_sha256, before.expected_sha256)
        self.assertEqual(acknowledged.active.phase, before.phase)
        self.assertTrue(save_succeeded(acknowledged, snapshot(cleanup_warning=True)).active.cleanup_warning_pending)

    def test_no_warning_is_not_invented(self):
        self.assertFalse(save_succeeded(ready(), snapshot()).active.cleanup_warning_pending)

    def test_a_b_a_and_ack_only_target_work(self):
        a = save_succeeded(ready(), snapshot(cleanup_warning=True))
        b = activate(a, **identity(B))
        self.assertFalse(b.active.cleanup_warning_pending)
        acknowledged = acknowledge_cleanup_warning(b, a.active_id)
        self.assertEqual(acknowledged.active_id, B)
        returned = activate(b, **identity())
        self.assertTrue(returned.active.cleanup_warning_pending)
        self.assertFalse(activate(acknowledged, **identity()).active.cleanup_warning_pending)

    def test_ack_never_clears_failure_or_enables_retry(self):
        for error in (RecoveryConflict('fake'), RecoveryLimitError('fake'), RecoverySaveUncertain('b' * 64)):
            state = save_failed(save_succeeded(ready(), snapshot(cleanup_warning=True)), error)
            old = state.active
            ack = acknowledge_cleanup_warning(state, state.active_id)
            self.assertEqual(ack.active.phase, old.phase)
            self.assertEqual(ack.active.expected_sha256, old.expected_sha256)
            self.assertEqual(ack.active.last_error, old.last_error)
            self.assertFalse(can_save(ack))


class CleanupWarningUITests(unittest.TestCase):
    setUp = autosave_tests.AutosaveTests.setUp
    edit = autosave_tests.AutosaveTests.edit
    context = autosave_tests.AutosaveTests.context
    path = autosave_tests.AutosaveTests.path

    def test_warning_persists_until_click_then_new_warning_returns(self):
        original_save = RecoveryStore.save
        def warned(store, work, *, expected_sha256):
            return replace(original_save(store, work, expected_sha256=expected_sha256), cleanup_warning=True)
        with patch.object(RecoveryStore, 'save', warned):
            self.edit()
        path = self.path()
        before = path.read_bytes()
        token = self.context().expected_sha256
        self.app.run()
        self.assertTrue(self.context().cleanup_warning_pending)
        next(b for b in self.app.button if b.label == '잠금 정리 경고 확인').click().run()
        self.assertFalse(self.app.exception)
        self.assertFalse(self.context().cleanup_warning_pending)
        self.assertEqual(self.context().expected_sha256, token)
        self.assertEqual(path.read_bytes(), before)
        with patch.object(RecoveryStore, 'save', warned):
            self.app.run()
        self.assertTrue(self.context().cleanup_warning_pending)

    def test_refresh_failure_warning_ack_does_not_unlock_autosave(self):
        from recovery import RecoveryDiscoveryLimit
        original_save = RecoveryStore.save
        def warned(store, work, *, expected_sha256):
            return replace(original_save(store, work, expected_sha256=expected_sha256), cleanup_warning=True)
        with patch.object(RecoveryStore, 'save', warned):
            self.edit()
        token = self.context().expected_sha256
        before = self.path().read_bytes()
        with patch.object(RecoveryStore, 'discover', side_effect=RecoveryDiscoveryLimit('entries')):
            next(b for b in self.app.button if b.label == '복구 후보 다시 확인').click().run()
        self.assertTrue(any('잠금 정리 경고' in w.value for w in self.app.warning))
        with patch.object(RecoveryStore, 'save') as save:
            next(b for b in self.app.button if b.label == '잠금 정리 경고 확인').click().run()
            self.app.run()
        save.assert_not_called()
        self.assertFalse(self.app.exception)
        self.assertTrue(self.app.session_state['recovery_discovery_refresh_failed'])
        self.assertFalse(self.app.session_state['recovery_discovery_clear'])
        self.assertFalse(self.context().cleanup_warning_pending)
        self.assertEqual(self.context().expected_sha256, token)
        self.assertEqual(self.path().read_bytes(), before)

    def test_no_warning_has_no_ack_button(self):
        self.edit()
        self.assertFalse(any(b.label == '잠금 정리 경고 확인' for b in self.app.button))

    def test_incomplete_restore_blocks_notification_widgets(self):
        from recovery_restore import RESTORE_TRANSACTION, RestoreTransaction
        self.edit()
        contexts = self.app.session_state['recovery_contexts']
        self.app.session_state['recovery_contexts'] = replace(contexts, entries=(replace(contexts.active, cleanup_warning_pending=True),))
        self.app.session_state[RESTORE_TRANSACTION] = RestoreTransaction('blocked')
        self.app.run()
        self.assertFalse(self.app.exception)
        self.assertEqual(len(self.app.button), 0)
        self.assertTrue(self.context().cleanup_warning_pending)
