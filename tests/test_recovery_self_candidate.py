import unittest
from dataclasses import replace
from recovery import RecoveryCandidate, RecoveryDiscovery
from recovery_context import owns_only_candidate, save_succeeded, UNKNOWN_HASH
from test_recovery_context import ready, snapshot, A, B, HASH
import test_recovery_autosave as base
from test_recovery_discovery import seed

class SelfCandidateTests(unittest.TestCase):
    def test_exact_binding_hash_and_single_candidate_required(self):
        state = save_succeeded(ready(), snapshot())
        candidate = RecoveryCandidate(A, '', '', HASH)
        discovery = RecoveryDiscovery((candidate,))
        # Test fixture source binding is synthetic; use real app source binding.
        state = replace(state, entries=(replace(state.active, source_key='new:' + A),))
        self.assertTrue(owns_only_candidate(state, A, discovery))
        for modified in (RecoveryDiscovery((candidate, replace(candidate, work_id=B))),
                         RecoveryDiscovery((replace(candidate, sha256='b'*64),)),
                         RecoveryDiscovery((candidate,), 1)):
            self.assertFalse(owns_only_candidate(state, A, modified))
        unknown = replace(state, entries=(replace(state.active, expected_sha256=UNKNOWN_HASH),))
        self.assertFalse(owns_only_candidate(unknown, A, discovery))
        self.assertFalse(owns_only_candidate(state, B, discovery))

class SelfCandidateUITests(unittest.TestCase):
    setUp = base.AutosaveTests.setUp
    edit = base.AutosaveTests.edit
    context = base.AutosaveTests.context
    path = base.AutosaveTests.path
    def test_refresh_then_multiple_edits_continue(self):
        self.edit()
        old = self.context()
        next(b for b in self.app.button if b.label == '복구 후보 다시 확인').click().run()
        for text in ('가상 수정1', '가상 수정2'):
            self.edit(text)
            from recovery import RecoveryStore
            self.assertEqual(RecoveryStore(self.root).load(old.recovery_work_id).work['원고'], text)
        self.assertEqual(self.context().recovery_work_id, old.recovery_work_id)
    def test_other_candidate_blocks(self):
        self.edit()
        before = self.path().read_bytes()
        seed(self.root)
        next(b for b in self.app.button if b.label == '복구 후보 다시 확인').click().run()
        self.edit('차단된 가상 수정')
        self.assertEqual(self.path().read_bytes(), before)
    def test_manual_transition_after_self_refresh_gets_independent_context(self):
        self.edit()
        old = self.context()
        old_path = self.path()
        old_bytes = old_path.read_bytes()
        next(b for b in self.app.button if b.label == '복구 후보 다시 확인').click().run()
        next(b for b in self.app.button if b.label == '새 작업 저장').click().run()
        self.edit('새 수동 작업의 가상 수정')
        new = self.context()
        self.assertNotEqual(new.recovery_work_id, old.recovery_work_id)
        from recovery import RecoveryStore
        self.assertEqual(RecoveryStore(self.root).load(new.recovery_work_id).work['원고'], '새 수동 작업의 가상 수정')
        # The old snapshot matched the saved file: moved out of discovery, bytes intact.
        self.assertFalse(old_path.exists())
        archived = list((self.root / 'data/private/recovery-archive').rglob(old_path.name))
        self.assertEqual([p.read_bytes() for p in archived], [old_bytes])
