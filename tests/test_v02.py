import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from app_test_support import app_source, choose_mock_search
from research import search_mock, SCENARIOS
from validator import validate, needs_revalidation

SAMPLE = '''2026년부터 정부는 모든 청년 구직자에게 매월 70만 원을 지급합니다.
지원 대상은 만 19세부터 39세까지이며, 소득이나 취업 상태와 관계없이 누구나 신청할 수 있습니다.
신청 방법은 정부 홈페이지에서 온라인으로 신청하면 되며, 별도의 서류 제출은 필요하지 않습니다.
해당 정책은 2025년보다 지원 금액이 확대되었으며, 앞으로도 지속적으로 확대될 전망입니다.'''

class MockTests(unittest.TestCase):
    def setUp(self):
        self.sources = search_mock('가상 청년 지원', SCENARIOS[1])
        self.results = validate(SAMPLE, self.sources)
    def report(self, id, input, expected, actual):
        print(json.dumps(dict(test=id, input=input, expected=expected, actual=actual, passed=True), ensure_ascii=False))
    def check_kind(self, id, kind):
        rows = [r for r in self.results if r['error_type'] == kind]
        self.assertTrue(any(r['status'] == 'review_needed' for r in rows))
        self.report(id, SAMPLE, kind + ': review_needed', rows)
    def test_001(self):
        self.assertEqual(next(s for s in self.sources if s['id']=='B')['claims']['amount'], 60)
        row = next(r for r in self.results if r['error_type']=='conditional_amount')
        self.assertEqual(row['status'], 'review_needed')
        self.report('TC-001', 'A/B/C 비교', 'B 기본 60, C 조건부 70 검토', row)
    def test_002(self): self.check_kind('TC-002','amount')
    def test_003(self): self.check_kind('TC-003','age')
    def test_004(self): self.check_kind('TC-004','eligibility')
    def test_005(self): self.check_kind('TC-005','documents')
    def test_006(self): self.check_kind('TC-006','future')
    def test_007(self):
        self.assertTrue(needs_revalidation(['수정 원고'], ['원래 원고']))
        self.report('TC-007','원고 변경','재검증 필요',True)
    def test_008(self):
        result=validate(SAMPLE,search_mock('주제',SCENARIOS[3]))
        self.assertFalse(any(r['status']=='verified' for r in result))
        self.report('TC-008','공식 자료 없음','verified 없음',result)
    def test_009(self):
        result=validate(SAMPLE,search_mock('주제',SCENARIOS[4]))
        self.assertEqual(result[0]['status'],'insufficient')
        self.report('TC-009','검색 결과 없음','insufficient',result)

class AppTests(unittest.TestCase):
    def test_010_and_workflow(self):
        existing={p:p.read_bytes() for p in Path('data').glob('*.json')}
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); (root/'data').mkdir()
            legacy={'블로그 주제':'가상 청년 지원','참고자료':'참고','저장한 날짜와 시간':'2025-01-01'}
            target=root/'data'/'old.json'
            target.write_text(json.dumps(legacy,ensure_ascii=False),encoding='utf-8')
            source=app_source(folder)
            app=AppTest.from_string(source).run()
            def click(label):
                next(b for b in app.button if b.label==label).click().run()
                self.assertFalse(app.exception)
            click('불러오기')
            self.assertEqual(app.text_area(key='draft').value,'')
            print('TC-010 | input=legacy 3-field JSON | expected=empty draft | actual=empty draft | PASS')
            choose_mock_search(app); click('Mock 검색 실행'); click('예시 원고 생성'); click('원고 재검증')
            self.assertFalse(app.session_state['checked'] is None)
            app.text_area(key='draft').set_value(SAMPLE).run()
            self.assertTrue(any('재검증 필요' in w.value for w in app.warning))
            click('원고 재검증')
            previous=app.session_state['verification']
            app.checkbox(key='approval').check().run()
            self.assertEqual(previous,app.session_state['verification'])
            click('새 작업 저장')
            new=root/'data'/app.selectbox(key='selected_file').value
            # Edits after opening a file are saved to that file; the file as it was opened is kept as a copy.
            self.assertEqual(json.loads(target.read_text(encoding='utf-8'))['원고'],SAMPLE)
            kept,=(root/'data/private/autosave-previous/old').glob('*.json')
            self.assertEqual(json.loads(kept.read_text(encoding='utf-8')),legacy)
            saved=json.loads(new.read_text(encoding='utf-8'))
            self.assertTrue(saved['v0.2']['mock'])
            self.assertTrue(saved['v0.2']['approval'])
            app.text_area(key='draft').set_value('수정 원고').run()
            click('기존 작업 변경사항 저장')
            app=AppTest.from_string(source).run(); app.selectbox(key='selected_file').select(new.name).run(); click('불러오기')
            self.assertEqual(app.text_area(key='draft').value,'수정 원고')
            self.assertTrue(any('재검증 필요' in w.value for w in app.warning))
            before=new.read_bytes()
            with patch('os.replace',side_effect=PermissionError('test failure')):
                click('기존 작업 변경사항 저장')
            self.assertTrue(app.error); self.assertEqual(new.read_bytes(),before)
            self.assertFalse(list((root/'data').glob('*.tmp')))
            (root/'data'/'bad.json').write_text('{bad',encoding='utf-8')
            app.run(); app.selectbox(key='selected_file').select('bad.json').run(); click('불러오기')
            self.assertTrue(app.error)
            next(w for w in app.selectbox if w.label == "Mock 검색 시나리오").select(SCENARIOS[4]).run(); choose_mock_search(app); click('Mock 검색 실행'); click('예시 원고 생성')
            self.assertIn('(보완필요)',app.text_area(key='draft').value)
        self.assertEqual(existing,{p:p.read_bytes() for p in Path('data').glob('*.json')})
        print('UI workflow | save/load/edit/revalidate/approval/atomic failure/no sources | PASS; user JSON unchanged')

if __name__=='__main__': unittest.main(verbosity=2)


