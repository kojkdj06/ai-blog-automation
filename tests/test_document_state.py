import base64
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
from streamlit.testing.v1 import AppTest
from app_test_support import app_source, choose_mock_search
from document_fetcher import FetchedDocument,MockDocumentFetcher
from document_state import (search_results,new_book,source_key,attempt_mock,record_document,validate_book,
                            evidence_status,evidence_revision,state_label,document_availability,for_work)
from research import search_for_app
from search_types import SearchResult
from storage import validate_work


def fixtures():
    rows=search_for_app('topic','최신 공식 자료')
    return rows,search_results(rows,[])

class DocumentStateTests(unittest.TestCase):
    def setUp(self):
        self.rows,self.sources=fixtures(); self.book=new_book(self.sources,'work-one','run-one')
    def test_initial_states_and_mock_success_are_distinct(self):
        source=self.sources[0]; key=source_key(source)
        self.assertEqual(self.book['results'][key]['state'],'not_attempted')
        after=attempt_mock(self.book,source)
        self.assertEqual(after['results'][key]['state'],'succeeded')
        self.assertIn('Mock',state_label(after['results'][key]))
        self.assertEqual(document_availability(after['results'][key]),'mock_fixture')
        self.assertEqual(self.book['results'][key]['state'],'not_attempted')
        validate_book(after,self.sources,'work-one')
    def test_failure_isolated_then_other_document_succeeds(self):
        broken=Mock(side_effect=OSError('SECRET RAW ERROR'))
        fetcher=Mock();fetcher.fetch=broken
        book=attempt_mock(self.book,self.sources[0],fetcher)
        book=attempt_mock(book,self.sources[1])
        states=[book['results'][source_key(s)]['state'] for s in self.sources]
        self.assertEqual(states,['failed','succeeded'])
        self.assertNotIn('SECRET RAW ERROR',json.dumps(book));validate_book(book,self.sources)
    def test_actual_collection_blocked_without_invoking_fetcher(self):
        source=SearchResult('real-id','title','tavily',url='https://example.org/',metadata={'summary':'NOT ORIGINAL'})
        book=new_book([source],'work','run'); fetcher=Mock(side_effect=AssertionError('no real fetch'))
        after=attempt_mock(book,source,fetcher)
        self.assertEqual(after['results'][source_key(source)]['state'],'blocked');fetcher.fetch.assert_not_called()
        self.assertNotIn('NOT ORIGINAL',json.dumps(after))
        validate_book(after,[source])
    def test_mock_path_rejects_actual_method_result(self):
        source=self.sources[0]
        fetcher=Mock()
        fetcher.fetch.return_value=FetchedDocument(source.source_id,original_url=source.url,method='real',
            access_status='blocked',error_type='disabled',error_reason='Actual method must not enter Mock path')
        after=attempt_mock(self.book,source,fetcher)
        doc=after['results'][source_key(source)]['attempts'][0]['document']
        self.assertEqual(doc['method'],'mock');self.assertEqual(doc['error_type'],'collection_error')
        self.assertEqual(after['results'][source_key(source)]['state'],'failed')
        validate_book(after,self.sources)
    def test_tls_diagnostic_fields_preserved_in_metadata_and_history(self):
        source=SearchResult('real','title','tavily',url='https://example.org/')
        book=new_book([source],'work','run')
        doc=FetchedDocument('real',original_url=source.url,method='real',access_status='failed',error_type='tls_validation_failed',
            error_reason='TLS 인증서 검증 실패',failure_stage='tls_handshake',tls_verify_code=20,tls_error_category='untrusted_chain')
        book=record_document(book,source,doc); book=record_document(book,source,doc)
        attempts=book['results'][source_key(source)]['attempts']
        self.assertEqual(len(attempts),2)
        for attempt in attempts:
            self.assertEqual(attempt['document']['tls_verify_code'],20)
            self.assertEqual(attempt['document']['failure_stage'],'tls_handshake')
            self.assertNotIn('content_base64',attempt['document'])
        validate_book(book,[source])
    def test_evidence_changes_do_not_imply_publication_or_revoke_approval(self):
        before=evidence_status(self.book,True)
        after=evidence_status(attempt_mock(self.book,self.sources[0]),True)
        self.assertNotEqual(before['evidence_revision'],after['evidence_revision'])
        self.assertTrue(after['user_approval_current']);self.assertTrue(after['evidence_review_required'])
        self.assertEqual(after['evidence_verification_status'],'insufficient');self.assertFalse(after['publication_ready'])
    def test_search_run_and_work_scopes_do_not_reuse_states(self):
        collected=attempt_mock(self.book,self.sources[0])
        fresh=new_book(self.sources,'work-one','run-two')
        other=new_book(self.sources,'work-two','run-one')
        for book in (fresh,other): self.assertTrue(all(row['state']=='not_attempted' for row in book['results'].values()))
        with self.assertRaises(ValueError):validate_book(collected,self.sources,'work-two')
        bad_source=SearchResult('other','other','mock')
        with self.assertRaises(ValueError):attempt_mock(collected,bad_source)
    def test_source_data_unmodified_no_summary_as_original(self):
        before=[s.to_dict() for s in self.sources]
        book=attempt_mock(self.book,self.sources[0])
        self.assertEqual(before,[s.to_dict() for s in self.sources])
        self.assertNotIn('content_base64',json.dumps(book))
    def test_real_success_reference_is_unconfirmed_without_file_access(self):
        source=SearchResult('id','title','tavily',url='https://example.org/')
        body=b'<!doctype html><html>fixture</html>'
        doc=FetchedDocument('id',original_url=source.url,final_url=source.url,http_status=200,method='real',access_status='fetched',
            content_type='text/html',collected_at='2026-11-07T00:00:00+09:00',content_base64=base64.b64encode(body).decode(),
            sha256=hashlib.sha256(body).hexdigest(),storage_path=str(Path('missing.bin').resolve()))
        book=record_document(new_book([source],'work'),source,doc)
        with patch('pathlib.Path.read_bytes',side_effect=AssertionError('do not open saved path')):
            self.assertEqual(document_availability(book['results'][source_key(source)]),'unconfirmed_reference')
            validate_book(book,[source]);self.assertFalse(evidence_status(book,True)['publication_ready'])
    def test_duplicate_search_items_do_not_create_widget_collisions(self):
        duplicate=search_results(self.rows+self.rows,[])
        self.assertEqual(len(duplicate),len(self.sources))
    def test_malformed_state_and_source_link_rejected(self):
        book=attempt_mock(self.book,self.sources[0]);key=source_key(self.sources[0])
        for field,value in [('state','verified'),('provider','other'),('attempts',{})]:
            bad=copy.deepcopy(book);bad['results'][key][field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):validate_book(bad,self.sources)
        bad=copy.deepcopy(book);bad['results'][key]['attempts'][0]['document']['content_base64']='not permitted'
        with self.assertRaises(ValueError):validate_book(bad,self.sources)
    def test_saved_status_flags_cannot_forge_publication(self):
        base={'블로그 주제':'a','참고자료':'b','저장한 날짜와 시간':'c','work_id':'work-one',
              'v0.2':{'sources':self.rows,'document_states':self.book}}
        validate_work(base)
        for field,value in [('publication_ready',True),('evidence_review_required',False),('evidence_verification_status','verified')]:
            bad=copy.deepcopy(base);bad['v0.2'][field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):validate_work(bad)
    def test_legacy_three_field_and_old_v02_compatible(self):
        base={'블로그 주제':'a','참고자료':'b','저장한 날짜와 시간':'c'}
        self.assertIs(validate_work(base),base)
        base['v0.2']={'schema_version':'0.2','sources':self.rows}
        validate_work(base)
    def test_new_work_copy_does_not_mutate_previous_book(self):
        new=for_work(self.book,'new-work')
        validate_book(new,self.sources,'new-work');self.assertEqual(self.book['work_id'],'work-one')

class DocumentStateAppTests(unittest.TestCase):
    def setUp(self):
        self.original={p:p.read_bytes() for p in Path('data').rglob('*') if p.is_file()}
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.code=app_source(self.tmp.name)
        self.app=AppTest.from_string(self.code).run();self.assertFalse(self.app.exception)
    def tearDown(self):
        self.assertEqual(self.original,{p:p.read_bytes() for p in Path('data').rglob('*') if p.is_file()})
    def click(self,label):
        next(b for b in self.app.button if b.label==label).click().run();self.assertFalse(self.app.exception)
    def prepare(self):
        self.app.text_input(key='topic').set_value('topic').run()
        self.app.text_area(key='references').set_value('refs').run()
        choose_mock_search(self.app);self.click('Mock 검색 실행');self.click('예시 원고 생성');self.click('원고 재검증')
    def collect(self,source_id):
        book=self.app.session_state['document_states']
        key=next(k for k,row in book['results'].items() if row['source_id']==source_id)
        widget='collect_'+book['search_run_id']+'_'+key
        self.app.button(key=widget).click().run();self.assertFalse(self.app.exception)
        return key
    def test_failure_isolation_editing_approval_evidence_and_roundtrip(self):
        self.prepare();self.app.checkbox(key='approval').check().run()
        before_draft=self.app.text_area(key='draft').value
        original_fetcher=MockDocumentFetcher()
        def collect(source):
            if source.source_id=='B':
                return FetchedDocument('B',method='mock',access_status='failed',error_type='tls_validation_failed',error_reason='Mock TLS 실패',
                    failure_stage='tls_handshake',tls_verify_code=20,tls_error_category='untrusted_chain')
            return original_fetcher.fetch(source)
        fetcher=Mock();fetcher.fetch.side_effect=collect
        with patch('document_state.MockDocumentFetcher',return_value=fetcher):key=self.collect('B')
        self.assertTrue(self.app.checkbox(key='approval').value)
        self.assertEqual(self.app.text_area(key='draft').value,before_draft)
        self.assertIsNone(self.app.session_state['checked'])
        self.assertTrue(self.app.session_state['evidence_review_required'])
        self.assertFalse(self.app.session_state['publication_ready'])
        other=self.collect('D');book=self.app.session_state['document_states']
        self.assertEqual(book['results'][key]['state'],'failed');self.assertEqual(book['results'][other]['state'],'succeeded')
        self.click('원고 재검증')
        self.assertTrue(self.app.session_state['evidence_review_required']);self.assertFalse(self.app.session_state['publication_ready'])
        self.click('새 작업 저장');target=self.root/'data'/self.app.selectbox(key='selected_file').value
        saved=json.loads(target.read_text(encoding='utf-8'));self.assertTrue(saved['v0.2']['approval'])
        self.assertFalse(saved['v0.2']['publication_ready']);self.assertIn('document_states',saved['v0.2'])
        self.app=AppTest.from_string(self.code).run();self.click('불러오기')
        self.assertTrue(self.app.checkbox(key='approval').value)
        self.assertEqual(self.app.session_state['document_states']['results'][key]['attempts'][0]['document']['tls_verify_code'],20)
        self.app.text_area(key='draft').set_value('edited after load').run()
        self.assertFalse(self.app.checkbox(key='approval').value);self.click('기존 작업 변경사항 저장')
    def test_new_search_resets_collection_only_and_keeps_same_draft_approval(self):
        self.prepare();self.app.checkbox(key='approval').check().run();self.collect('B')
        old_run=self.app.session_state['document_states']['search_run_id']
        self.click('Mock 검색 실행')
        book=self.app.session_state['document_states']
        self.assertNotEqual(book['search_run_id'],old_run)
        self.assertTrue(all(row['state']=='not_attempted' for row in book['results'].values()))
        self.assertTrue(self.app.checkbox(key='approval').value)
    def test_new_save_is_separate_work_and_old_saved_file_unchanged(self):
        self.prepare();self.collect('B');self.click('새 작업 저장')
        first=self.root/'data'/self.app.selectbox(key='selected_file').value;before=first.read_bytes()
        first_id=self.app.session_state['active_work_id'];self.click('새 작업 저장')
        self.assertNotEqual(self.app.session_state['active_work_id'],first_id)
        self.assertEqual(first.read_bytes(),before)
        self.assertEqual(self.app.session_state['document_states']['work_id'],self.app.session_state['active_work_id'])
    def test_old_json_load_defaults_to_not_attempted_without_auto_write(self):
        self.root.joinpath('data').mkdir()
        rows=search_for_app('old','최신 공식 자료')
        data={'블로그 주제':'old','참고자료':'old refs','저장한 날짜와 시간':'old time','v0.2':{'schema_version':'0.2','sources':rows}}
        target=self.root/'data'/'old.json';target.write_text(json.dumps(data),encoding='utf-8');before=target.read_bytes()
        self.app.run();self.click('불러오기')
        self.assertTrue(all(row['state']=='not_attempted' for row in self.app.session_state['document_states']['results'].values()))
        self.assertEqual(target.read_bytes(),before)
    def test_malformed_saved_state_shows_error_not_app_crash(self):
        self.prepare();self.click('새 작업 저장')
        target=self.root/'data'/self.app.selectbox(key='selected_file').value
        data=json.loads(target.read_text(encoding='utf-8'));data['v0.2']['document_states']['work_id']='wrong'
        target.write_text(json.dumps(data),encoding='utf-8');self.click('불러오기')
        self.assertTrue(self.app.error)
    def test_real_search_summary_state_does_not_use_actual_fetcher(self):
        next(w for w in self.app.selectbox if w.label == "검색 공급자").select('tavily').run()
        for metadata in ({'summary':'Search summary only'}, {}, {'summary':None}, {'summary':{'unknown':'value'}}):
            with self.subTest(metadata=metadata):
                result=SearchResult('real','Real title','tavily',url='https://example.org/',metadata=metadata)
                fake=Mock();fake.search.return_value=[result]
                with patch('research.get_search_provider',return_value=fake):
                    self.click('Tavily 검색 1회 승인')
                    self.click('Tavily 검색 실행')
                self.assertFalse(any('검색 자료가 없습니다' in item.value for item in self.app.info))
                self.click('실제 수집 비활성 사유 기록')
                entry=next(iter(self.app.session_state['document_states']['results'].values()))
                self.assertEqual(entry['state'],'blocked');self.assertEqual(entry['attempts'][0]['document']['error_type'],'actual_collection_disabled')
                self.assertFalse(self.app.session_state['publication_ready'])

if __name__=='__main__':unittest.main()
