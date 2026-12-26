"""Synthetic restore transactions; no real documents or network."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from app_test_support import app_source, button_errors, saved_work_fixture, without_file_autosave
from document_state import evidence_status
from recovery import RecoveryStore, RecoveryError
from recovery_context import UNKNOWN_HASH
from recovery_restore import prepare_restored_state, apply_session_patch
from test_recovery_discovery import seed
from test_recovery_adapter import OTHER_ID, CREATED_AT


class RestorePreparationTests(unittest.TestCase):
    def test_pure_detached_new_identity_and_all_safety_flags(self):
        with tempfile.TemporaryDirectory() as root:
            snapshot = seed(root)
        work = deepcopy(snapshot.work)
        work['v0.2'].update(approval=True, approved_version='old', draft_version='old',
                           verification=[dict(claim='가상', status='verified', error_type='amount', reason='가상', source_ids=[])])
        before = deepcopy(work)
        with patch('uuid.uuid4', side_effect=AssertionError('no UUID generation')):
            state = prepare_restored_state(work, new_work_id=OTHER_ID, created_at=CREATED_AT)
        self.assertEqual(work, before)
        self.assertEqual(state['active_work_id'], OTHER_ID)
        self.assertEqual(state['document_states']['work_id'], OTHER_ID)
        self.assertEqual(state['verification'], [])
        self.assertFalse(state['approval'])
        self.assertEqual(state['approved_version'], '')
        self.assertIsNone(state['checked'])
        self.assertEqual(state['manual_checked_revision'], '')
        self.assertFalse(evidence_status(state['document_states'], state['approval'])['publication_ready'])
        state['document_states']['results']['synthetic'] = {}
        self.assertEqual(work, before)

    def test_same_uuid_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            snapshot = seed(root)
        with self.assertRaises(RecoveryError):
            prepare_restored_state(snapshot.work, new_work_id=snapshot.work['work_id'], created_at=CREATED_AT)

    def test_apply_patch_rollback_only_touches_affected_keys(self):
        class FailOnce(dict):
            failed = False
            def __setitem__(self, key, value):
                if key == 'draft' and not self.failed:
                    self.failed = True
                    raise ValueError('synthetic failure')
                if key == 'button_state':
                    raise AssertionError('unrelated widget must not be rewritten')
                super().__setitem__(key, value)
        state = FailOnce(draft='old', editing_work=('old',), button_state=True)
        before = dict(state)
        with self.assertRaises(ValueError):
            apply_session_patch(state, {'topic': 'new', 'draft': 'new'}, ['editing_work'])
        from recovery_restore import RESTORE_TRANSACTION
        self.assertEqual(state[RESTORE_TRANSACTION].phase, 'rolled_back')
        self.assertEqual({k: v for k, v in state.items() if k != RESTORE_TRANSACTION}, before)

    def test_sources_history_preserved_but_collection_and_candidates_reset(self):
        from draft_revisions import edit_sentence
        from evidence_candidates import build_candidates
        from manual_sources import make_source, revision
        from test_recovery_adapter import inputs
        from recovery_adapter import build_recovery_work
        args = inputs()
        source = make_source('가상 자료', '가상 기관', text='가상 원문입니다.')
        candidates = build_candidates(args['draft'], [source], args['draft_title'], method='lexical_v5')
        after, entry = edit_sentence(args['draft'], candidates['sentences'][0],
                                    '가상 수정 문장입니다.', candidates['context_revision'])
        args['draft'] = after
        args['metadata'].update(manual_sources=[source], manual_sources_revision=revision([source]),
                                draft_revision_history=[entry])
        original = build_recovery_work(**args)
        state = prepare_restored_state(original, new_work_id=OTHER_ID, created_at=CREATED_AT)
        self.assertEqual(state['manual_sources'], [source])
        self.assertEqual(state['draft_revision_history'], [entry])
        self.assertIsNone(state['evidence_candidates'])
        self.assertTrue(all(row['state'] == 'not_attempted' and row['attempts'] == []
                            for row in state['document_states']['results'].values()))


class RestoreUITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.original = seed(self.root)
        self.store = RecoveryStore(self.root)
        self.original_path = self.store.path_for(self.original.work['work_id'])
        self.original_bytes = self.original_path.read_bytes()
        filename, content = saved_work_fixture()
        self.manual = self.root / 'data' / filename
        self.manual.write_bytes(content)
        self.manual_bytes = content
        without_file_autosave(self)
        self.app = AppTest.from_string(app_source(self.root)).run()
        self.click('불러오기')
        self.app.text_area(key='draft').set_value('현재 편집 내용은 실패 시 유지').run()
        self.old_binding = deepcopy(self.app.session_state['editing_work'])
        self.old_draft = self.app.text_area(key='draft').value

    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def restore(self):
        self.click('선택한 후보를 새 미저장 작업으로 복구')

    def assert_failed_unchanged(self):
        self.assertEqual(self.app.text_area(key='draft').value, self.old_draft)
        self.assertEqual(self.app.session_state['editing_work'], self.old_binding)
        self.assertTrue(any('복구를 중단' in w.value for w in self.app.warning))
        self.assertEqual(self.manual.read_bytes(), self.manual_bytes)

    def test_success_new_work_flags_and_files_preserved(self):
        self.restore()
        state = self.app.session_state
        new_id = state['active_work_id']
        self.assertNotEqual(new_id, self.original.work['work_id'])
        self.assertEqual(state['recovered_from_work_id'], self.original.work['work_id'])
        self.assertEqual(state['document_states']['work_id'], new_id)
        self.assertEqual(self.app.text_area(key='draft').value, self.original.work['원고'])
        self.assertNotIn('editing_work', state)
        self.assertIsNone(self.app.selectbox(key='selected_file').value)
        for key in ('approval', 'publication_ready'):
            self.assertFalse(state[key])
        self.assertEqual(state['evidence_verification_status'], 'insufficient')
        self.assertEqual(state['approved_version'], '')
        self.assertEqual(state['manual_checked_revision'], '')
        self.assertIsNone(state['checked'])
        self.assertEqual(state['verification'], [])
        self.assertEqual(self.original_path.read_bytes(), self.original_bytes)
        self.assertEqual(self.manual.read_bytes(), self.manual_bytes)

    def test_sha_changed_aborts_without_editing_or_binding_changes(self):
        modified = deepcopy(self.original.work)
        modified['블로그 주제'] = '가상 변경'
        self.store.save(modified, expected_sha256=self.original.sha256)
        self.restore()
        self.assert_failed_unchanged()

    def test_deleted_or_corrupt_candidate_aborts(self):
        for content in (None, '{FAKE-SECRET'):
            with self.subTest(content=content):
                if content is None:
                    self.original_path.unlink()  # Synthetic failure injection only.
                else:
                    self.original_path.write_text(content, encoding='utf8')
                self.restore()
                self.assert_failed_unchanged()

    def test_preparation_failure_preserves_existing_session(self):
        with patch('recovery_restore.prepare_recovery_work', side_effect=RecoveryError('FAKE-SECRET')):
            self.restore()
        self.assert_failed_unchanged()
        self.assertNotIn('FAKE-SECRET', str([w.value for w in self.app.warning]))

    def test_mid_apply_failure_rolls_back_ui_and_manual_binding(self):
        from streamlit.runtime.state.session_state_proxy import SessionStateProxy
        original_set = SessionStateProxy.__setitem__
        failed = False
        def fail_once(proxy, key, value):
            nonlocal failed
            if key == 'draft' and not failed:
                failed = True
                raise ValueError('synthetic state assignment failure')
            return original_set(proxy, key, value)
        with patch.object(SessionStateProxy, '__setitem__', fail_once):
            self.restore()
        self.assertTrue(failed)
        self.assertEqual(self.app.text_area(key='draft').value, self.old_draft)
        self.assertEqual(self.app.session_state['editing_work'], self.old_binding)
        self.assertTrue(any('복구 적용 실패' in w.value for w in self.app.warning))
        self.assertEqual(self.original_path.read_bytes(), self.original_bytes)

    def test_stale_form_values_do_not_override_restored_draft(self):
        self.app.session_state['sentence_revision_old_epoch_old'] = '오래된 수정'
        self.app.session_state['manual_new_title'] = '오래된 자료'
        self.restore()
        self.app.run()
        self.assertEqual(self.app.text_area(key='draft').value, self.original.work['원고'])
        self.assertNotIn('sentence_revision_old_epoch_old', self.app.session_state)
        new_key = 'manual_new_' + self.app.session_state['manual_form_epoch'] + '_title'
        self.assertEqual(self.app.text_input(key=new_key).value, '')
        self.assertNotIn('manual_new_title', self.app.session_state)

    def test_new_manual_save_and_old_save_blocked(self):
        self.restore()
        self.click('기존 작업 변경사항 저장')
        self.assertTrue(button_errors(self.app))
        self.assertEqual(self.manual.read_bytes(), self.manual_bytes)
        self.click('새 작업 저장')
        self.assertFalse(button_errors(self.app))
        self.assertEqual(len(list((self.root / 'data').glob('blog_*.json'))), 2)
        self.assertEqual(self.manual.read_bytes(), self.manual_bytes)
        self.assertEqual(self.original_path.read_bytes(), self.original_bytes)

    def test_autosave_uses_new_uuid_and_never_original_token(self):
        original_save = RecoveryStore.save
        calls = []
        def record(store, work, *, expected_sha256):
            calls.append((work['work_id'], expected_sha256))
            return original_save(store, work, expected_sha256=expected_sha256)
        with patch.object(RecoveryStore, 'save', record):
            self.restore()
            restored_id = self.app.session_state['active_work_id']
            self.app.text_area(key='draft').set_value('복구 후 가상 편집').run()
        self.assertEqual(calls[0], (restored_id, None))
        self.assertEqual(calls[1][0], restored_id)
        self.assertIsInstance(calls[1][1], str)
        self.assertNotEqual(calls[1][1], self.original.sha256)
        self.assertEqual(self.app.session_state['recovery_contexts'].active.recovery_work_id, restored_id)
        self.assertEqual(self.original_path.read_bytes(), self.original_bytes)

    def test_manual_success_continues_autosave_with_fresh_context(self):
        self.restore()
        old = self.app.session_state['recovery_contexts'].active
        self.click('새 작업 저장')
        self.app.text_area(key='draft').set_value('신규 수동 저장 후 추가 편집').run()
        new = self.app.session_state['recovery_contexts'].active
        self.assertNotEqual(new.recovery_work_id, old.recovery_work_id)
        self.assertNotEqual(new.expected_sha256, old.expected_sha256)
        saved = self.store.load(new.recovery_work_id)
        self.assertEqual(saved.work['원고'], '신규 수동 저장 후 추가 편집')
        self.assertEqual(self.original_path.read_bytes(), self.original_bytes)
        self.assertEqual(self.manual.read_bytes(), self.manual_bytes)

    def test_manual_failure_preserves_recovery_context(self):
        self.restore()
        old = self.app.session_state['recovery_contexts'].active
        with patch('storage.os.rename', side_effect=PermissionError('synthetic')):
            self.click('새 작업 저장')
        self.assertTrue(button_errors(self.app))
        self.assertEqual(self.app.session_state['recovery_contexts'].active, old)

    def test_candidate_path_replacement_with_link_aborts(self):
        target = self.root / 'synthetic-target.json'
        target.write_bytes(self.original_bytes)
        self.original_path.unlink()
        try:
            self.original_path.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest('Symlink creation unavailable')
        self.restore()
        self.assert_failed_unchanged()
        self.assertEqual(target.read_bytes(), self.original_bytes)
