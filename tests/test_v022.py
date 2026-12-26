import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from app_test_support import app_source, button_errors, without_file_autosave
from research import search_mock
from storage import atomic_write, validate_work

class StableTests(unittest.TestCase):
    def setUp(self):
        self.original={p:p.read_bytes() for p in Path('data').glob('*.json')}
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.source=app_source(str(self.root))
        self.app=AppTest.from_string(self.source).run()
    def tearDown(self):
        self.assertEqual(self.original,{p:p.read_bytes() for p in Path('data').glob('*.json')})
    def click(self,label):
        next(b for b in self.app.button if b.label==label).click().run()
        self.assertFalse(self.app.exception)
    def save(self):
        self.app.text_input(key='topic').set_value('주제').run()
        self.app.text_area(key='references').set_value('자료').run()
        self.click('예시 원고 생성'); self.click('새 작업 저장')
        return self.root/'data'/self.app.selectbox(key='selected_file').value
    def approve(self):
        self.app.checkbox(key='approval').check().run()
        self.assertTrue(self.app.checkbox(key='approval').value)
    def test_edit_invalidates_approval_and_check(self):
        self.save(); self.click('원고 재검증'); self.approve()
        self.app.text_area(key='draft').set_value('수정됨').run()
        self.assertFalse(self.app.checkbox(key='approval').value)
        self.assertIsNone(self.app.session_state['checked'])
        self.assertTrue(any('재검증 필요' in w.value for w in self.app.warning))
    def test_unchanged_save_rerun_and_reload_keep_approval(self):
        path=self.save(); self.approve(); self.click('기존 작업 변경사항 저장')
        self.app.run(); self.assertTrue(self.app.checkbox(key='approval').value)
        self.click('기존 작업 변경사항 저장'); self.click('불러오기')
        self.assertTrue(self.app.checkbox(key='approval').value)
        self.app=AppTest.from_string(self.source).run(); self.click('불러오기')
        self.assertTrue(self.app.checkbox(key='approval').value)
    def test_wrong_target_even_same_fields_blocked(self):
        one=self.save(); self.click('새 작업 저장')
        two=self.root/'data'/self.app.selectbox(key='selected_file').value
        before=one.read_bytes()
        self.app.selectbox(key='selected_file').select(one.name).run()
        self.click('기존 작업 변경사항 저장')
        self.assertTrue(self.app.error); self.assertEqual(one.read_bytes(),before)
        self.assertNotEqual(one,two)
    def test_changed_inputs_save_and_external_change_blocked(self):
        path=self.save()
        self.app.text_input(key='topic').set_value('다른 주제').run(); self.click('동일 작업의 주제 수정'); self.click('기존 작업 변경사항 저장')
        self.assertFalse(self.app.error)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['블로그 주제'], '다른 주제')
        self.click('불러오기')
        before=path.read_bytes()
        path.write_bytes(before+b' ')
        self.click('기존 작업 변경사항 저장'); self.assertTrue(self.app.error)
        self.assertIn('외부 파일 변경 감지', self.app.error[0].value)
        self.assertEqual(path.read_bytes(),before+b' ')
    def test_legacy_approval_not_trusted(self):
        path=self.save()
        data=json.loads(path.read_text(encoding='utf-8'))
        data['v0.2']['schema_version']='0.2'
        data['v0.2']['approval']=True
        for key in ('draft_version','approved_version'):
            data['v0.2'].pop(key,None)
        path.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
        self.click('불러오기')
        self.assertFalse(self.app.checkbox(key='approval').value)
        self.click('기존 작업 변경사항 저장'); self.assertTrue(self.app.success)
    def test_malformed_nested_json_shows_error(self):
        path=self.save()
        good=json.loads(path.read_text(encoding='utf-8'))
        variants=[('sources',[{'id':'B'}]),('verification',[{'claim':7}]),('source_evaluations',[None]),('checked',['a']),('approval','yes')]
        for key,value in variants:
            with self.subTest(key=key):
                bad=copy.deepcopy(good); bad['v0.2'][key]=value
                path.write_text(json.dumps(bad),encoding='utf-8')
                self.click('불러오기'); self.assertTrue(self.app.error)
        path.write_text('{bad',encoding='utf-8'); self.click('불러오기'); self.assertTrue(self.app.error)
    def test_nested_claim_types(self):
        data={'블로그 주제':'a','참고자료':'b','저장한 날짜와 시간':'c','v0.2':{'sources':search_mock('a')}}
        validate_work(data)
        for value in ('19-34',[19,'34'],[True,34]):
            bad=copy.deepcopy(data); bad['v0.2']['sources'][0]['claims']['age']=value
            with self.assertRaises(ValueError): validate_work(bad)
    def test_atomic_new_failure_cleanup_and_no_overwrite(self):
        without_file_autosave(self)
        self.root.joinpath('data').mkdir()
        self.app.text_input(key='topic').set_value('주제').run().run()
        # Autosave is independent: failed manual creation must preserve the
        # complete pre-existing file set, including recovery JSON/lock files.
        before_files = {p.relative_to(self.root): p.read_bytes()
                        for p in self.root.rglob('*') if p.is_file()}
        with patch('storage.os.rename',side_effect=PermissionError('simulated')):
            self.click('새 작업 저장')
        self.assertTrue(button_errors(self.app))
        self.assertEqual({p.relative_to(self.root): p.read_bytes()
                          for p in self.root.rglob('*') if p.is_file()}, before_files)
        path=self.save(); before=path.read_bytes()
        data=json.loads(before)
        with self.assertRaises(FileExistsError): atomic_write(path,data,new=True)
        self.assertEqual(path.read_bytes(),before)
        with patch('storage.os.fsync',side_effect=OSError('disk error')):
            self.click('새 작업 저장')
        self.assertTrue(button_errors(self.app))
        self.assertEqual(list((self.root/'data').glob('*.tmp')),[])
        self.assertEqual(path.read_bytes(),before)

if __name__=='__main__': unittest.main()
