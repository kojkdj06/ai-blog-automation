"""After "새 작업 저장", this session's matching autosave leaves discovery; nothing else does."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from app_test_support import app_source, without_file_autosave
from recovery import RecoveryConflict, RecoveryError, RecoveryStore

SAVE = '새 작업 저장'
OVERWRITE = '기존 작업 변경사항 저장'


class SavedCleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.recovery = self.root / 'data/private/recovery'
        self.archive = self.root / 'data/private/recovery-archive'
        without_file_autosave(self)
        self.app = self.start()

    def start(self):
        app = AppTest.from_string(app_source(self.root)).run()
        self.assertFalse(app.exception)
        return app

    def edit(self, app, text):
        app.text_area(key='draft').set_value(text).run()
        self.assertFalse(app.exception)
        return app.session_state['recovery_contexts'].active.recovery_work_id

    def click(self, app, label):
        next(b for b in app.button if b.label == label).click().run()
        self.assertFalse(app.exception)

    def snapshots(self):
        return sorted(p.name for p in self.recovery.glob('*.json')) if self.recovery.exists() else []

    def archived(self):
        return sorted(p.relative_to(self.archive).as_posix()
                      for p in self.archive.rglob('*') if p.is_file()) if self.archive.exists() else []

    def manual_files(self):
        return sorted(p.name for p in (self.root / 'data').glob('blog_*.json'))

    def warnings(self, app):
        return [w.value for w in app.warning]

    def test_new_save_archives_own_snapshot_and_creates_no_duplicate(self):
        own = self.edit(self.app, '가상 원고입니다.')
        self.assertEqual(self.snapshots(), [own + '.json'])
        before = (self.recovery / (own + '.json')).read_bytes()
        self.click(self.app, SAVE)
        self.assertEqual(len(self.manual_files()), 1)
        self.assertEqual(self.snapshots(), [])
        folder = next(self.archive.iterdir())
        self.assertTrue(folder.name.endswith('-saved-' + own))
        self.assertEqual(sorted(p.name for p in folder.iterdir()), [own + '.json', own + '.lock'])
        self.assertEqual((folder / (own + '.json')).read_bytes(), before)
        # Further reruns without edits must not write a new-ID duplicate.
        self.app.run()
        self.app.run()
        self.assertFalse(self.app.exception)
        self.assertEqual(self.snapshots(), [])
        self.assertFalse(any('자동 저장' in w for w in self.warnings(self.app)))

    def test_editing_after_save_resumes_autosave_once(self):
        self.edit(self.app, '가상 원고입니다.')
        self.click(self.app, SAVE)
        self.app.text_area(key='draft').set_value('저장 뒤 수정한 가상 원고입니다.').run()
        self.assertFalse(self.app.exception)
        names = self.snapshots()
        self.assertEqual(len(names), 1)
        self.assertEqual(RecoveryStore(self.root).load(names[0][:-5]).work['원고'], '저장 뒤 수정한 가상 원고입니다.')

    def test_save_edit_overwrite_leaves_no_candidate_for_next_session(self):
        self.edit(self.app, '가상 원고입니다.')
        self.click(self.app, SAVE)
        saved = self.manual_files()
        edited = self.edit(self.app, '저장 뒤 이어서 쓴 가상 원고입니다.')
        self.assertEqual(self.snapshots(), [edited + '.json'])
        self.click(self.app, OVERWRITE)
        self.assertEqual(self.manual_files(), saved)
        self.assertIn('저장 뒤 이어서 쓴', (self.root / 'data' / saved[0]).read_text(encoding='utf-8'))
        self.assertEqual(self.snapshots(), [])
        self.assertTrue(any(name.endswith(edited + '.json') for name in self.archived()))
        self.app.run()
        self.assertEqual(self.snapshots(), [])
        later = self.start()
        self.assertTrue(later.session_state['recovery_discovery_clear'])
        self.assertFalse([w for w in self.warnings(later) if '복구' in w or '자동 저장' in w])

    def test_overwrite_archive_failure_keeps_save_and_warns(self):
        self.edit(self.app, '가상 원고입니다.')
        self.click(self.app, SAVE)
        saved = self.manual_files()
        edited = self.edit(self.app, '저장 뒤 이어서 쓴 가상 원고입니다.')
        with patch.object(RecoveryStore, 'archive', side_effect=RecoveryError('synthetic')) as archive:
            self.click(self.app, OVERWRITE)
            self.app.run()
        self.assertEqual(archive.call_count, 1)
        self.assertIn('저장 뒤 이어서 쓴', (self.root / 'data' / saved[0]).read_text(encoding='utf-8'))
        self.assertEqual(self.snapshots(), [edited + '.json'])

    def test_next_launch_has_no_candidate_and_autosave_is_allowed(self):
        self.edit(self.app, '가상 원고입니다.')
        self.click(self.app, SAVE)
        later = self.start()
        self.assertTrue(later.session_state['recovery_discovery_clear'])
        self.assertFalse([w for w in self.warnings(later) if '복구' in w or '자동 저장' in w])
        own = self.edit(later, '다음 실행의 새 가상 원고입니다.')
        self.assertEqual(self.snapshots(), [own + '.json'])

    def test_other_session_snapshot_is_kept(self):
        other_app = self.start()  # Both sessions open on a clear folder, then both autosave.
        own = self.edit(self.app, '가상 원고입니다.')
        other = self.edit(other_app, '다른 세션의 가상 원고입니다.')
        other_bytes = (self.recovery / (other + '.json')).read_bytes()
        self.click(self.app, SAVE)
        self.assertEqual(self.snapshots(), [other + '.json'])
        self.assertEqual((self.recovery / (other + '.json')).read_bytes(), other_bytes)
        self.assertTrue(any(name.endswith(own + '.json') for name in self.archived()))
        self.assertFalse(any(other in name for name in self.archived()))

    def test_snapshot_with_different_content_is_kept(self):
        own = self.edit(self.app, '가상 원고입니다.')
        before = (self.recovery / (own + '.json')).read_bytes()
        # Edit and save in one interaction: the snapshot still holds the previous draft.
        self.app.text_area(key='draft').set_value('저장 직전에 바꾼 가상 원고입니다.')
        self.click(self.app, SAVE)
        self.assertEqual(len(self.manual_files()), 1)
        self.assertEqual(self.snapshots(), [own + '.json'])
        self.assertEqual((self.recovery / (own + '.json')).read_bytes(), before)
        self.assertEqual(self.archived(), [])

    def test_archive_failure_keeps_manual_save_and_warns_once(self):
        own = self.edit(self.app, '가상 원고입니다.')
        with patch.object(RecoveryStore, 'archive', side_effect=RecoveryError('synthetic')) as archive:
            self.click(self.app, SAVE)
            self.app.run()
        self.assertEqual(archive.call_count, 1)
        self.assertEqual(len(self.manual_files()), 1)
        self.assertEqual(self.app.session_state['selected_file'], self.manual_files()[0])
        self.assertEqual(self.snapshots(), [own + '.json'])
        self.assertEqual(self.archived(), [])

    def test_archive_failure_message_is_shown(self):
        self.edit(self.app, '가상 원고입니다.')
        with patch.object(RecoveryStore, 'archive', side_effect=RecoveryError('synthetic')):
            self.click(self.app, SAVE)
        self.assertTrue(any('자동 저장본을 정리하지 못했습니다' in w for w in self.warnings(self.app)))


class StoreArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        without_file_autosave(self)
        app = AppTest.from_string(app_source(self.root)).run()
        app.text_area(key='draft').set_value('가상 원고입니다.').run()
        self.work_id = app.session_state['recovery_contexts'].active.recovery_work_id
        self.store = RecoveryStore(self.root)
        self.snapshot = self.store.load(self.work_id)

    def test_changed_checksum_keeps_snapshot(self):
        target = self.root / 'data/private/recovery-archive/x'
        with self.assertRaises(RecoveryConflict):
            self.store.archive(self.work_id, expected_sha256='0' * 64, destination=target)
        self.assertTrue(self.store.path_for(self.work_id).exists())
        self.assertFalse(any(target.glob('*.json')))

    def test_destination_inside_recovery_is_rejected(self):
        with self.assertRaises(RecoveryError):
            self.store.archive(self.work_id, expected_sha256=self.snapshot.sha256,
                               destination=self.store.root / 'inner')
        self.assertTrue(self.store.path_for(self.work_id).exists())

    def test_matching_checksum_moves_json_and_lock(self):
        target = self.root / 'data/private/recovery-archive/y'
        self.assertTrue(self.store.archive(self.work_id, expected_sha256=self.snapshot.sha256, destination=target))
        self.assertFalse(self.store.path_for(self.work_id).exists())
        self.assertEqual(sorted(p.name for p in target.iterdir()),
                         [self.work_id + '.json', self.work_id + '.lock'])
        self.assertEqual(self.store.discover().candidates, ())


if __name__ == '__main__':
    unittest.main()
