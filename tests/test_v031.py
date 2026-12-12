import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from streamlit.testing.v1 import AppTest
from app_test_support import app_source, choose_mock_search
from research import SCENARIOS, get_search_provider, search_mock, search_for_app, ProviderUnavailableError
from search_types import SearchResult, from_legacy_mock, to_legacy_mock
from storage import validate_work

class SearchContractTests(unittest.TestCase):
    def test_common_mock_contract(self):
        results=get_search_provider().search('주제',SCENARIOS[1])
        self.assertEqual([r.source_id for r in results],list('ABCD'))
        for row in results:
            self.assertEqual(row.provider,'mock')
            self.assertIsNone(row.url)
            self.assertEqual(row.original_access_status,'mock')
            self.assertEqual(row.evidence,[])
            self.assertEqual(SearchResult.from_dict(row.to_dict()),row)
            self.assertTrue(row.metadata['mock'])
    def test_all_scenarios_preserved(self):
        for scenario, ids in zip(SCENARIOS,['BD','ABCD','CD','CD','']):
            with self.subTest(scenario=scenario), patch('research.datetime') as clock:
                clock.now.return_value.isoformat.return_value='2026-11-06T10:00:00+09:00'
                original=search_mock('주제',scenario)
                adapted=search_for_app('주제',scenario)
                self.assertEqual(''.join(r['id'] for r in adapted),ids)
                for row,old in zip(adapted,original):
                    common=row.pop('search_result')
                    self.assertEqual(row,old)
                    self.assertEqual(common['metadata']['legacy_record'],old)
    def test_missing_metadata_unknown_not_fabricated(self):
        row=SearchResult.from_dict({'source_id':'X','title':'검색 제목','provider':'future'})
        self.assertEqual(row.metadata,{})
        self.assertIsNone(row.published_at)
        self.assertIsNone(row.collected_at)
        self.assertIsNone(row.source_type)
        self.assertEqual(row.original_access_status,'unknown')
        minimal=from_legacy_mock({'id':'A','title':'가상 자료','mock':True})
        self.assertIsNone(minimal.url)
        self.assertIsNone(minimal.published_at)
        self.assertEqual(minimal.evidence,[])
    def test_reject_malformed_results(self):
        good={'source_id':'X','title':'제목','provider':'future'}
        variants=[None,[],{},dict(good,source_id=4),dict(good,title=''),dict(good,url='mock://X'),
                  dict(good,published_at='not a date'),dict(good,metadata=[]),
                  dict(good,evidence=[{'text':4,'location':None}],original_access_status='fetched'),
                  dict(good,evidence=[{'text':'요약문','location':None}]),dict(good,extra=1)]
        for value in variants:
            with self.subTest(value=value), self.assertRaises(ValueError):
                SearchResult.from_dict(value)
    def test_evidence_distinct_from_summary_and_no_mock_adapter_for_real(self):
        row=SearchResult('X','검색 결과','future',metadata={'summary':'검색 요약'})
        self.assertEqual(row.evidence,[])
        with self.assertRaises(ValueError): to_legacy_mock(row)
        row=SearchResult('X','원문','future',url='https://example.org/doc', original_access_status='fetched',
                         evidence=[{'text':'원문 발췌','location':'문단 3'}])
        self.assertEqual(row.evidence[0]['location'],'문단 3')
        with self.assertRaises(ValueError): to_legacy_mock(row)
    def test_unconnected_provider_no_network_or_fallback(self):
        with patch('socket.socket',side_effect=AssertionError('network forbidden')), patch('research.search_mock',side_effect=AssertionError('fallback forbidden')):
            for mode in ('real','unknown'):
                with self.subTest(mode=mode), self.assertRaises(ProviderUnavailableError):
                    search_for_app('주제',mode=mode)
    def test_saved_common_structure_validation(self):
        data={'블로그 주제':'주제','참고자료':'자료','저장한 날짜와 시간':'2026',
              'v0.2':{'sources':search_for_app('주제')}}
        validate_work(data)
        bad=copy.deepcopy(data)
        bad['v0.2']['sources'][0]['search_result']['evidence']=[{'text':'가짜 원문','location':None}]
        with self.assertRaises(ValueError): validate_work(bad)
        bad=copy.deepcopy(data); bad['v0.2']['sources'][0]['claims']['amount']=100
        with self.assertRaises(ValueError): validate_work(bad)

class SearchAppTests(unittest.TestCase):
    def test_ui_roundtrip_and_approval_and_error(self):
        existing={p:p.read_bytes() for p in Path('data').glob('*.json')}
        with tempfile.TemporaryDirectory() as folder:
            source=app_source(folder)
            app=AppTest.from_string(source).run()
            def click(label):
                next(b for b in app.button if b.label==label).click().run()
                self.assertFalse(app.exception)
            self.assertEqual(next(w for w in app.selectbox if w.label == "검색 공급자").value,'tavily')
            choose_mock_search(app)
            app.text_input(key='topic').set_value('주제').run()
            click('Mock 검색 실행'); click('예시 원고 생성'); click('원고 재검증')
            app.checkbox(key='approval').check().run(); click('새 작업 저장')
            path=Path(folder)/'data'/app.selectbox(key='selected_file').value
            saved=json.loads(path.read_text(encoding='utf-8'))
            self.assertIn('search_result',saved['v0.2']['sources'][0])
            checked=app.session_state['checked']
            app=AppTest.from_string(source).run(); click('불러오기')
            self.assertTrue(app.checkbox(key='approval').value)
            self.assertEqual(app.session_state['checked'],checked)
            click('기존 작업 변경사항 저장')
            app.text_area(key='draft').set_value('새 원고').run()
            self.assertFalse(app.checkbox(key='approval').value)
            self.assertIsNone(app.session_state['checked'])
            next(w for w in app.selectbox if w.label == "검색 공급자").select('real').run()
            with patch('socket.create_connection',side_effect=AssertionError('network forbidden')), patch('urllib.request.urlopen',side_effect=AssertionError('HTTP forbidden')):
                click('Mock 검색 실행')
            self.assertTrue(app.error)
            self.assertIn('연결되지 않았습니다',app.error[0].value)
            self.assertEqual(app.session_state['sources'],[])
            self.assertEqual(app.session_state['verification'][0]['status'],'insufficient')
        self.assertEqual(existing,{p:p.read_bytes() for p in Path('data').glob('*.json')})

if __name__=='__main__': unittest.main()
