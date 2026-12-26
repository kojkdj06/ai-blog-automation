"""Editable work content must not participate in save-target identity."""
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from app_test_support import app_source, button_errors, saved_work_fixture, without_file_autosave
from document_state import evidence_revision
from storage import atomic_write, digest, read_work_snapshot, replace_work, _work_write_lock


def competing_save(path, body, ready, outcomes):
    data, expected = read_work_snapshot(path)
    data['원고'] = body
    ready.wait(10)
    try:
        replace_work(path, data, expected)
    except ValueError as error:
        outcomes.put(('conflict', body, data['원고'], str(error)))
    else:
        outcomes.put(('saved', body, data['원고'], ''))


def hold_save_lock(path, ready):
    with _work_write_lock(path):
        ready.wait(10)
        multiprocessing.Event().wait(30)


class ConcurrentSaveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'work.json'
        self.original = {'블로그 주제': '가상 주제', '원고': '원본', '참고자료': '보존 자료',
                         '저장한 날짜와 시간': '2026-11-23'}
        atomic_write(self.path, self.original)
        self.ctx = multiprocessing.get_context('spawn')

    def close_process(self, worker):
        if worker.is_alive():
            worker.terminate()
        worker.join(10)

    def test_two_processes_accept_only_one_save_of_shared_snapshot(self):
        gate, outcomes = self.ctx.Barrier(2), self.ctx.Queue()
        self.addCleanup(outcomes.close)
        for body in ('편집 A', '편집 B'):
            worker = self.ctx.Process(target=competing_save, args=(self.path, body, gate, outcomes))
            worker.start()
            self.addCleanup(self.close_process, worker)
        results = {entry[0]: entry[1:] for entry in (outcomes.get(timeout=15), outcomes.get(timeout=15))}
        self.assertEqual(set(results), {'saved', 'conflict'})
        accepted, _, _ = results['saved']
        rejected, retained, message = results['conflict']
        self.assertEqual(rejected, retained)
        self.assertIn('외부 파일 변경 감지', message)
        self.assertEqual(read_work_snapshot(self.path)[0], dict(self.original, 원고=accepted))

    def test_os_releases_save_lock_after_process_termination(self):
        ready = self.ctx.Barrier(2)
        worker = self.ctx.Process(target=hold_save_lock, args=(self.path, ready))
        worker.start()
        self.addCleanup(self.close_process, worker)
        expected = digest(self.path)
        ready.wait(10)
        worker.terminate()
        worker.join(10)
        self.assertIsNotNone(worker.exitcode)
        self.assertEqual(digest(self.path), expected)
        saved = dict(self.original, 원고='다시 저장')
        replace_work(self.path, saved, expected)
        self.assertEqual(read_work_snapshot(self.path)[0], saved)


class SavePolicyTests(unittest.TestCase):
    """The save buttons on their own. Autosave to the same file has its own tests (test_work_autosave)."""

    @classmethod
    def setUpClass(cls):
        cls.saved_work = saved_work_fixture()  # tuple[str, bytes], never a session or dict

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        filename, content = self.saved_work
        (self.root / 'data').mkdir()
        self.path = self.root / 'data' / filename
        self.path.write_bytes(content)
        without_file_autosave(self)
        self.app = AppTest.from_string(app_source(self.root)).run()
        self.click('불러오기')

    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def read(self):
        return json.loads(self.path.read_text(encoding='utf-8'))

    def edit(self, key, value):
        widgets = self.app.text_input if key == 'topic' else self.app.text_area
        widgets(key=key).set_value(value).run()
        if key == 'topic':
            self.click('동일 작업의 주제 수정')

    def save(self):
        self.click('기존 작업 변경사항 저장')
        self.assertFalse(button_errors(self.app))
        self.assertEqual(self.app.session_state['editing_work'][4], digest(self.path))

    def test_topic_edit_saves_same_work_and_reloads(self):
        original = self.read()
        self.edit('topic', '2026년 청년 취업 지원 정책 - 수정본')
        self.save()
        self.assertEqual(self.read()['work_id'], original['work_id'])
        self.assertEqual(self.read()['저장한 날짜와 시간'], original['저장한 날짜와 시간'])
        self.assertEqual(self.read()['블로그 주제'], self.app.session_state['topic'])
        self.click('불러오기')
        self.assertEqual(self.app.text_input(key='topic').value, '2026년 청년 취업 지원 정책 - 수정본')

    def test_references_edit_saves_and_reloads(self):
        self.edit('references', '수정 참고자료')
        self.save()
        self.assertEqual(self.read()['참고자료'], '수정 참고자료')
        self.click('불러오기')
        self.assertEqual(self.app.text_area(key='references').value, '수정 참고자료')

    def test_draft_edit_saves_and_reloads(self):
        self.edit('draft', '수정 원고')
        self.save()
        self.assertEqual(self.read()['원고'], '수정 원고')
        self.assertEqual(self.read()['v0.2']['draft_body'], '수정 원고')
        self.click('불러오기')
        self.assertEqual(self.app.text_area(key='draft').value, '수정 원고')

    def test_consecutive_saves_refresh_baseline(self):
        for key, value in [('topic', '새 주제'), ('references', '새 자료'), ('draft', '새 원고')]:
            before = digest(self.path)
            self.edit(key, value)
            self.save()
            self.assertNotEqual(before, digest(self.path))
        self.save()
        self.assertEqual(len(list((self.root / 'data').glob('*.json'))), 1)
        self.assertEqual(self.read()['블로그 주제'], '새 주제')
        self.assertEqual(self.read()['참고자료'], '새 자료')

    def test_different_file_selection_blocked(self):
        before = self.path.read_bytes()
        self.click('새 작업 저장')
        self.app.selectbox(key='selected_file').select(self.path.name).run()
        self.click('기존 작업 변경사항 저장')
        self.assertIn('저장 대상 불일치', str(button_errors(self.app)))
        self.assertEqual(self.path.read_bytes(), before)

    def test_changed_work_id_blocked(self):
        data = self.read()
        data['work_id'] = 'other-work'
        data['v0.2']['document_states']['work_id'] = 'other-work'
        data['v0.2']['evidence_revision'] = evidence_revision(data['v0.2']['document_states'])
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        before = self.path.read_bytes()
        self.click('기존 작업 변경사항 저장')
        self.assertIn('저장 대상 불일치', str(button_errors(self.app)))
        self.assertEqual(self.path.read_bytes(), before)

    def test_two_sessions_preserve_the_unsaved_draft_on_conflict(self):
        other = AppTest.from_string(app_source(self.root)).run()
        next(b for b in other.button if b.label == '불러오기').click().run()
        other.text_area(key='draft').set_value('두 번째 탭의 편집').run()
        self.edit('draft', '첫 번째 탭의 편집')
        self.save()
        next(b for b in other.button if b.label == '기존 작업 변경사항 저장').click().run()
        self.assertIn('외부 파일 변경 감지', str(button_errors(other)))
        self.assertEqual(other.text_area(key='draft').value, '두 번째 탭의 편집')
        self.assertEqual(self.read()['원고'], '첫 번째 탭의 편집')

    def test_external_change_blocked_without_updating_baseline(self):
        binding = self.app.session_state['editing_work']
        self.path.write_bytes(self.path.read_bytes() + b' ')
        before = self.path.read_bytes()
        self.click('기존 작업 변경사항 저장')
        self.assertIn('외부 파일 변경 감지', str(button_errors(self.app)))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.app.session_state['editing_work'], binding)

    def test_topic_and_references_revoke_approval_and_need_revalidation(self):
        for key in ('topic', 'references'):
            with self.subTest(key=key):
                self.click('원고 재검증')
                self.app.checkbox(key='approval').check().run()
                self.assertTrue(self.app.session_state['approval'])
                self.edit(key, '변경 ' + key)
                self.assertFalse(self.app.session_state['approval'])
                self.assertEqual(self.app.session_state['approved_version'], '')
                self.assertIsNone(self.app.session_state['checked'])
                if key == 'topic':
                    self.assertTrue(any('이전 원고' in w.value for w in self.app.warning))
                    self.click('현재 주제에 맞게 이전 원고를 확인했음')
                self.assertTrue(any('재검증 필요' in w.value for w in self.app.warning))
                self.save()
                meta = self.read()['v0.2']
                self.assertFalse(meta['approval'])
                self.assertTrue(meta['revalidation_needed'])
                self.assertTrue(meta['evidence_review_required'])
                self.assertFalse(meta['publication_ready'])
                self.click('불러오기')
                self.assertFalse(self.app.session_state['approval'])
                self.assertFalse(self.app.session_state['publication_ready'])

    def test_failed_write_preserves_file_and_save_baseline(self):
        before = self.path.read_bytes()
        binding = self.app.session_state['editing_work']
        self.edit('topic', '새 주제')
        with patch('storage.os.replace', side_effect=PermissionError('simulated')):
            self.click('기존 작업 변경사항 저장')
        self.assertTrue(button_errors(self.app))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.app.session_state['editing_work'], binding)
        self.assertFalse(list(self.path.parent.glob('*.tmp')))
        self.save()

    def test_confirmation_does_not_bind_the_contents_written_by_another_save(self):
        binding = self.app.session_state['editing_work']
        self.edit('draft', '내 편집')
        original_replace = os.replace

        def replace_then_external_edit(source, target):
            original_replace(source, target)
            external = self.read()
            external['원고'] = '다른 편집'
            self.path.write_text(json.dumps(external, ensure_ascii=False), encoding='utf-8')

        with patch('storage.os.replace', side_effect=replace_then_external_edit):
            self.click('기존 작업 변경사항 저장')
        self.assertTrue(any('저장 결과 확인 불가' in item.value for item in self.app.warning))
        self.assertFalse(any('저장되었습니다' in item.value for item in self.app.success))
        self.assertEqual(self.app.session_state['editing_work'], binding)
        self.assertEqual(self.app.text_area(key='draft').value, '내 편집')
        self.assertEqual(self.read()['원고'], '다른 편집')

    def test_post_replace_confirmation_error_keeps_old_binding_and_reports_uncertainty(self):
        binding = self.app.session_state['editing_work']
        self.edit('draft', '가상 변경 원고')
        with patch('storage.digest', side_effect=[digest(self.path), PermissionError('FAKE-PRIVATE')]):
            self.click('기존 작업 변경사항 저장')
        self.assertTrue(any('저장 결과 확인 불가' in warning.value for warning in self.app.warning))
        self.assertNotIn('FAKE-PRIVATE', str([warning.value for warning in self.app.warning]))
        self.assertFalse(any('저장되었습니다' in item.value for item in self.app.success))
        self.assertEqual(self.read()['원고'], '가상 변경 원고')
        self.assertEqual(self.app.session_state['editing_work'], binding)
        self.assertEqual(self.app.text_area(key='draft').value, '가상 변경 원고')

    def test_new_save_confirmation_error_does_not_switch_active_work(self):
        old_bytes = self.path.read_bytes()
        old_id = self.app.session_state['active_work_id']
        old_binding = self.app.session_state['editing_work']
        with patch('storage.digest', side_effect=PermissionError('FAKE-PRIVATE')):
            self.click('새 작업 저장')
        self.assertTrue(any('저장 결과 확인 불가' in warning.value for warning in self.app.warning))
        self.assertFalse(any('저장되었습니다' in item.value for item in self.app.success))
        self.assertEqual(self.path.read_bytes(), old_bytes)
        self.assertEqual(len(list(self.path.parent.glob('*.json'))), 2)
        self.assertEqual(self.app.session_state['active_work_id'], old_id)
        self.assertEqual(self.app.session_state['editing_work'], old_binding)

    def test_legacy_file_without_work_id_remains_editable(self):
        self.path = self.root / 'data' / 'legacy.json'
        self.path.write_text(json.dumps({'블로그 주제': '옛 주제', '참고자료': '옛 자료',
                                        '저장한 날짜와 시간': 'old'}), encoding='utf-8')
        self.app.run()
        self.app.selectbox(key='selected_file').select(self.path.name).run()
        self.click('불러오기')
        self.edit('topic', '수정 주제')
        self.edit('references', '수정 자료')
        self.save()
        self.click('불러오기')
        self.assertEqual(self.app.text_input(key='topic').value, '수정 주제')
        self.assertEqual(self.app.text_area(key='references').value, '수정 자료')
        self.save()


if __name__ == '__main__':
    unittest.main()
