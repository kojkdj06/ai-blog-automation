"""Synthetic pure state transitions: no recovery files or Streamlit."""
from dataclasses import replace
import unittest

from recovery import RecoveryConflict, RecoveryLimitError, RecoverySaveUncertain, Snapshot
from recovery_context import (Contexts, UNKNOWN_HASH, activate, can_save,
                              candidates_checked, decline_recovery, manual_load_result,
                              manual_save_result, save_failed, save_succeeded)

A = '00000000-0000-4000-8000-000000000001'
B = '00000000-0000-4000-8000-000000000002'
TIME = '2026-11-12T00:00:00+00:00'
HASH = 'a' * 64


def identity(work_id=A, content=True):
    return dict(recovery_work_id=work_id, created_at=TIME,
                source_key='synthetic:' + work_id, has_content=content)


def ready():
    return candidates_checked(activate(Contexts(), **identity()), snapshot_sha256=None)


def snapshot(**kwargs):
    return Snapshot({'work_id': A, '저장한 날짜와 시간': TIME}, HASH, TIME, **kwargs)


class RecoveryContextTests(unittest.TestCase):
    def test_unknown_is_distinct_from_confirmed_absence(self):
        state = activate(Contexts(), **identity())
        self.assertIs(state.active.expected_sha256, UNKNOWN_HASH)
        self.assertFalse(can_save(state))
        checked = candidates_checked(state, snapshot_sha256=None)
        self.assertIsNone(checked.active.expected_sha256)
        self.assertTrue(can_save(checked))
        self.assertIs(state.active.expected_sha256, UNKNOWN_HASH)

    def test_blank_initial_work_is_blocked(self):
        state = activate(Contexts(), **identity(content=False))
        state = candidates_checked(state, snapshot_sha256=None)
        self.assertFalse(can_save(state))
        self.assertTrue(can_save(activate(state, **identity(content=True))))
        self.assertFalse(can_save(Contexts()))

    def test_a_b_a_context_isolation(self):
        a = save_succeeded(ready(), snapshot())
        b = activate(a, **dict(identity(B), created_at='2026-11-13T00:00:00+00:00'))
        self.assertIs(b.active.expected_sha256, UNKNOWN_HASH)
        returned = activate(b, **identity())
        self.assertEqual(returned.active, a.active)
        self.assertEqual(len(returned.entries), 2)
        self.assertEqual(a.active.expected_sha256, HASH)

    def test_manual_new_save_success_preserves_previous_context(self):
        old = save_succeeded(ready(), snapshot())
        new = manual_save_result(old, success=True, **identity(B))
        self.assertEqual(new.active_id, B)
        self.assertEqual(len(new.entries), 2)
        self.assertEqual(next(c for c in new.entries if c.recovery_work_id == A), old.active)
        self.assertFalse(can_save(new))

    def test_manual_failure_is_exact_noop(self):
        old = ready()
        self.assertIs(manual_save_result(old, success=False), old)
        self.assertIs(manual_load_result(old, success=False), old)

    def test_manual_load_does_not_reuse_hash_even_for_known_work(self):
        old = save_succeeded(ready(), snapshot())
        loaded = manual_load_result(old, success=True, **identity())
        self.assertIs(loaded.active.expected_sha256, UNKNOWN_HASH)
        self.assertEqual(loaded.active.phase, 'pending')
        self.assertFalse(can_save(loaded))
        other = manual_load_result(old, success=True, **identity(B))
        self.assertIs(other.active.expected_sha256, UNKNOWN_HASH)

    def test_legacy_id_is_not_converted(self):
        with self.assertRaises(ValueError):
            activate(Contexts(), **dict(identity(), recovery_work_id='legacy:fake.json'))
        state = activate(Contexts(), **dict(identity(), source_key='legacy:fake.json'))
        self.assertEqual(state.active.recovery_work_id, A)
        self.assertFalse(hasattr(state.active, 'manual_write_permission'))

    def test_identity_collision_rejected(self):
        old = ready()
        for change in (dict(created_at='2026-11-14T00:00:00+00:00'), dict(source_key='other')):
            with self.assertRaises(ValueError):
                activate(old, **dict(identity(), **change))

    def test_found_candidate_and_decline_preserve_token_and_block(self):
        pending = activate(Contexts(), **identity())
        found = candidates_checked(pending, snapshot_sha256=HASH)
        self.assertFalse(can_save(found))
        declined = decline_recovery(found)
        self.assertEqual(declined.active.expected_sha256, HASH)
        self.assertEqual(declined.active.last_error, 'candidate_preserved')
        self.assertFalse(can_save(declined))
        with self.assertRaises(ValueError):
            candidates_checked(declined, snapshot_sha256=None)
        self.assertFalse(can_save(activate(declined, **identity())))

    def test_three_errors_pause_and_never_automatically_retry(self):
        for error, code in ((RecoveryConflict('sensitive'), 'conflict'),
                            (RecoveryLimitError('sensitive'), 'limit'),
                            (RecoverySaveUncertain('b' * 64), 'save_uncertain')):
            with self.subTest(code=code):
                old = save_succeeded(ready(), snapshot())
                failed = save_failed(old, error)
                self.assertFalse(can_save(failed))
                self.assertEqual(failed.active.last_error, code)
                self.assertEqual(failed.active.phase, 'paused')
                if code == 'save_uncertain':
                    self.assertIs(failed.active.expected_sha256, UNKNOWN_HASH)
                else:
                    self.assertEqual(failed.active.expected_sha256, HASH)
                with self.assertRaises(ValueError):
                    save_succeeded(failed, snapshot())
                with self.assertRaises(ValueError):
                    candidates_checked(failed, snapshot_sha256=None)
                self.assertFalse(can_save(activate(failed, **identity())))

    def test_cleanup_warning_keeps_confirmed_hash_and_warning(self):
        state = save_succeeded(ready(), snapshot(cleanup_warning=True, changed=True))
        self.assertEqual(state.active.expected_sha256, HASH)
        self.assertEqual(state.active.last_error, 'cleanup_warning')
        self.assertTrue(can_save(state))
        self.assertEqual(state.active.created_at, TIME)

    def test_unchanged_reruns_keep_context_and_save_token(self):
        old = save_succeeded(ready(), snapshot(changed=False))
        rerun = activate(old, **identity())
        self.assertEqual(rerun.active, old.active)
        self.assertEqual(save_succeeded(rerun, snapshot(changed=False)).active, old.active)

    def test_invalid_candidate_token_not_equivalent_to_absence(self):
        for token in (UNKNOWN_HASH, '', True, 'A' * 64):
            with self.subTest(token=token), self.assertRaises(ValueError):
                candidates_checked(activate(Contexts(), **identity()), snapshot_sha256=token)

    def test_wrong_save_result_identity_or_timestamp_rejected(self):
        for work in ({'work_id': B, '저장한 날짜와 시간': TIME},
                     {'work_id': A, '저장한 날짜와 시간': 'other'}):
            with self.assertRaises(ValueError):
                save_succeeded(ready(), replace(snapshot(), work=work))
        with self.assertRaises(ValueError):
            save_succeeded(activate(Contexts(), **identity()), snapshot())

    def test_invalid_context_inputs(self):
        for change in (dict(created_at='2026-11-12'), dict(source_key=''),
                       dict(has_content='yes'), dict(recovery_work_id=None)):
            with self.assertRaises(ValueError):
                activate(Contexts(), **dict(identity(), **change))
