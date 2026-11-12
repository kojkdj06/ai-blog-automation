"""Synthetic discovery and candidate UI; all files live in temporary roots."""
from dataclasses import asdict
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from app_test_support import app_source
from recovery import RecoveryStore, RecoveryError, RecoveryLimitError
from recovery_adapter import build_recovery_work
from test_recovery_adapter import inputs, WORK_ID, OTHER_ID


def seed(root, work_id=WORK_ID, title='가상 복구 제목'):
    args = inputs()
    args['recovery_work_id'] = work_id
    args['metadata']['document_states']['work_id'] = work_id
    from document_state import evidence_status
    args['metadata']['evidence_revision'] = evidence_status(args['metadata']['document_states'])['evidence_revision']
    args['draft_title'] = title
    return RecoveryStore(root).save(build_recovery_work(**args), expected_sha256=None)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = RecoveryStore(self.root)

    def test_missing_directory_is_empty_without_creation(self):
        self.assertEqual(self.store.discover().candidates, ())
        self.assertFalse(self.store.root.exists())

    def test_multiple_validated_minimal_summaries(self):
        first = seed(self.root)
        second = seed(self.root, OTHER_ID, '두 번째 가상 제목')
        result = self.store.discover()
        self.assertEqual(result.rejected, 0)
        self.assertEqual(len(result.candidates), 2)
        by_id = {c.work_id: c for c in result.candidates}
        self.assertEqual(by_id[WORK_ID].saved_at, first.saved_at)
        self.assertEqual(by_id[OTHER_ID].sha256, second.sha256)
        self.assertEqual(by_id[WORK_ID].title, '가상 복구 제목')
        self.assertEqual(set(asdict(by_id[WORK_ID])), {'work_id','title','saved_at','sha256'})
        self.assertNotIn('가상 원고입니다.', str(result))

    def test_only_canonical_filenames_reach_load(self):
        seed(self.root)
        for name in ('not-uuid.json', WORK_ID.replace('-', '') + '.json',
                     OTHER_ID + '.JSON', 'legacy:secret.json', 'notes.txt'):
            # ':' cannot be created on Windows; all other cases remain portable.
            if os.name == 'nt' and ':' in name:
                continue
            (self.store.root / name).write_text('FAKE-PRIVATE-CONTENT', encoding='utf8')
        with patch.object(self.store, 'load', wraps=self.store.load) as load:
            result = self.store.discover()
        self.assertEqual([call.args[0] for call in load.call_args_list], [WORK_ID])
        self.assertEqual(result.rejected, 0)

    def test_corrupt_json_is_counted_without_content_or_filename(self):
        seed(self.root)
        (self.store.path_for(OTHER_ID)).write_text('{FAKE-API-KEY', encoding='utf8')
        result = self.store.discover()
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.rejected, 1)
        self.assertNotIn('FAKE-API-KEY', str(result))

    def test_symlink_candidate_and_directory_rejected(self):
        seed(self.root)
        try:
            self.store.path_for(OTHER_ID).symlink_to(self.store.path_for(WORK_ID))
        except (OSError, NotImplementedError):
            self.skipTest('Symlink creation unavailable on this platform')
        self.assertEqual(self.store.discover().rejected, 1)
        alias = self.root / 'alias'
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(RecoveryError):
            RecoveryStore(alias).discover()

    def test_path_escape_id_never_loaded(self):
        with self.assertRaises(RecoveryError):
            self.store.path_for('../escape')
        with self.assertRaises(RecoveryError):
            self.store.load('../escape')
        self.assertFalse((self.root / 'data').exists())

    def test_directory_replacement_detected(self):
        seed(self.root)
        original = self.store._directories
        count = 0
        def changed():
            nonlocal count
            count += 1
            value = original()
            return value + (('simulated replacement', (0, 1)),) if count > 1 else value
        with patch.object(self.store, '_directories', side_effect=changed):
            with self.assertRaises(RecoveryError):
                self.store.discover()

    def test_bounded_scan_and_invalid_limit(self):
        seed(self.root)
        for limit in (0, True, '2', 1):
            with self.assertRaises(RecoveryLimitError):
                self.store.discover(max_entries=limit)

    def test_listing_does_not_write_or_delete_json(self):
        seed(self.root)
        path = self.store.path_for(WORK_ID)
        before = path.read_bytes(), path.stat().st_mtime_ns
        with patch('recovery.atomic_write', side_effect=AssertionError('no write')):
            self.store.discover()
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)


class CandidateUITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def start(self):
        self.app = AppTest.from_string(app_source(self.root)).run()
        self.assertFalse(self.app.exception)

    def test_candidates_block_autosave_and_selection_never_applies(self):
        seed(self.root)
        seed(self.root, OTHER_ID, '두 번째 가상 제목')
        with patch.object(RecoveryStore, 'save') as save:
            self.start()
            self.app.text_area(key='draft').set_value('현재 가상 편집 원고').run()
            self.app.selectbox(key='recovery_candidate_selection').select(OTHER_ID).run()
            self.app.run()
        save.assert_not_called()
        self.assertEqual(self.app.text_area(key='draft').value, '현재 가상 편집 원고')
        self.assertEqual(self.app.session_state['recovery_candidate_selection'], OTHER_ID)
        self.assertFalse(self.app.session_state['approval'])
        self.assertFalse(self.app.session_state['publication_ready'])
        self.assertEqual(len(self.app.selectbox(key='recovery_candidate_selection').options), 2)

    def test_continue_preserves_candidates_and_manual_save_works(self):
        seed(self.root)
        store = RecoveryStore(self.root)
        path = store.path_for(WORK_ID)
        before = path.read_bytes()
        self.start()
        next(b for b in self.app.button if b.label == '새 작업으로 계속').click().run()
        self.app.text_area(key='draft').set_value('새 가상 수동 작업').run()
        self.app.run()
        self.assertEqual(self.app.session_state['recovery_candidate_choice'], 'new')
        next(b for b in self.app.button if b.label == '새 작업 저장').click().run()
        self.assertFalse(self.app.exception)
        self.assertFalse(self.app.error)
        self.assertTrue(list((self.root / 'data').glob('blog_*.json')))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(len(list(store.root.glob('*.json'))), 1)

    def test_corruption_blocks_and_error_hides_content(self):
        store = RecoveryStore(self.root)
        store.root.mkdir(parents=True)
        store.path_for(WORK_ID).write_text('{FAKE-KEY-DO-NOT-SHOW', encoding='utf8')
        with patch.object(RecoveryStore, 'save') as save:
            self.start()
            self.app.text_area(key='draft').set_value('가상 원고').run()
        save.assert_not_called()
        self.assertTrue(any('검증할 수 없는' in w.value for w in self.app.warning))
        self.assertNotIn('FAKE-KEY', str([w.value for w in self.app.warning]))

    def test_inspection_failure_blocks_without_retry_or_exception_text(self):
        with patch.object(RecoveryStore, 'discover', side_effect=RecoveryError('FAKE-SECRET')) as discover, \
                patch.object(RecoveryStore, 'save') as save:
            self.start()
            self.app.text_area(key='draft').set_value('가상 원고').run()
            self.app.run()
        self.assertEqual(discover.call_count, 1)
        save.assert_not_called()
        self.assertNotIn('FAKE-SECRET', str([w.value for w in self.app.warning]))
