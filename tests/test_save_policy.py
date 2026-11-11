"""Editable work content must not participate in save-target identity."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from app_test_support import app_source, saved_work_fixture
from document_state import evidence_revision
from storage import digest


class SavePolicyTests(unittest.TestCase):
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

    def save(self):
        self.click('기존 작업 변경사항 저장')
        self.assertFalse(self.app.error)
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
        self.assertIn('저장 대상 불일치', self.app.error[0].value)
        self.assertEqual(self.path.read_bytes(), before)

    def test_changed_work_id_blocked(self):
        data = self.read()
        data['work_id'] = 'other-work'
        data['v0.2']['document_states']['work_id'] = 'other-work'
        data['v0.2']['evidence_revision'] = evidence_revision(data['v0.2']['document_states'])
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        before = self.path.read_bytes()
        self.click('기존 작업 변경사항 저장')
        self.assertIn('저장 대상 불일치', self.app.error[0].value)
        self.assertEqual(self.path.read_bytes(), before)

    def test_external_change_blocked_without_updating_baseline(self):
        binding = self.app.session_state['editing_work']
        self.path.write_bytes(self.path.read_bytes() + b' ')
        before = self.path.read_bytes()
        self.click('기존 작업 변경사항 저장')
        self.assertIn('외부 파일 변경 감지', self.app.error[0].value)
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
        self.assertTrue(self.app.error)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.app.session_state['editing_work'], binding)
        self.assertFalse(list(self.path.parent.glob('*.tmp')))
        self.save()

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
