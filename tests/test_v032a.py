import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from uuid import uuid4
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from concurrent.futures import ThreadPoolExecutor
from streamlit.testing.v1 import AppTest
from app_test_support import app_source
from search_budget import CreditLedger, BudgetError
from tavily_provider import TavilyProvider, TavilyError, convert_response, live_search
from research import get_search_provider
from search_types import to_legacy_mock

FAKE={'results':[{'title':'検索結果','url':'https://example.org/article','content':'検索の要約','raw_content':'not evidence'}],'usage':{'credits':1}}

class TavilyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'budget.db'
        self.ledger=CreditLedger.initialize(self.path,'test',100,used=10,reserved=2)
        self.env=patch.dict(os.environ,{'TAVILY_API_KEY':'fake-unit-test-secret'},clear=False)
        self.env.start(); self.addCleanup(self.env.stop)
    def provider(self,transport=None):
        return TavilyProvider(enabled=True,ledger=self.ledger,transport=transport or (lambda *args:copy.deepcopy(FAKE)))
    def approved_search(self, provider, topic='q'):
        token = str(uuid4())
        provider.approve(topic, work_id='work', approval_id=token)
        return provider.search(topic, work_id='work', approval_id=token)
    def test_conversion_and_no_verified_evidence(self):
        row=self.approved_search(self.provider(), 'query')[0]
        self.assertEqual(row.provider,'tavily'); self.assertEqual(row.metadata['summary'],FAKE['results'][0]['content'])
        self.assertEqual(row.original_access_status,'not_fetched'); self.assertEqual(row.evidence,[])
        self.assertEqual(row.metadata['verification_status'],'insufficient')
        self.assertIsNone(row.published_at); self.assertIsNone(row.source_type)
        self.assertNotIn('raw_content',row.to_dict())
        with self.assertRaises(ValueError): to_legacy_mock(row)
        stats=self.ledger.stats()
        self.assertEqual(stats['used_credits'],11); self.assertEqual(stats['reserved_credits'],2); self.assertEqual(stats['call_attempts'],1)
    def test_disabled_transport_and_default_mock_no_network(self):
        with patch('socket.socket',side_effect=AssertionError('network')), patch('tavily_provider.live_search',side_effect=AssertionError('live call')):
            self.assertTrue(get_search_provider().search('query','최신 공식 자료'))
            with self.assertRaises(TavilyError) as caught: TavilyProvider().search('query')
            self.assertEqual(caught.exception.code,'disabled')
            with self.assertRaises(TavilyError): live_search({},'unused')
    def test_missing_key_and_missing_ledger_block(self):
        with patch.dict(os.environ,{'TAVILY_API_KEY':''}), patch('tavily_provider.live_search',side_effect=AssertionError('live')):
            with self.assertRaises(TavilyError) as caught: self.provider().search('query')
            self.assertEqual(caught.exception.code,'missing_key')
        with self.assertRaises(BudgetError): TavilyProvider(enabled=True).search('query')
        self.assertEqual(self.ledger.stats()['call_attempts'],0)
    def test_budget_expected_and_reserved_boundary(self):
        ledger=CreditLedger.initialize(Path(self.tmp.name)/'small.db','test',10,used=6,reserved=2)
        with self.assertRaises(BudgetError): self.approved_search(TavilyProvider(enabled=True,ledger=ledger,transport=lambda *a:self.fail('called')))
        self.assertEqual(ledger.stats()['call_attempts'],0)
        ledger=CreditLedger.initialize(Path(self.tmp.name)/'edge.db','test',10,used=6,reserved=1)
        self.approved_search(TavilyProvider(enabled=True,ledger=ledger,transport=lambda *a:FAKE))
        with self.assertRaises(BudgetError): self.approved_search(
            TavilyProvider(enabled=True,ledger=ledger,transport=lambda *a:self.fail('called')))
        self.assertEqual(ledger.stats()['used_credits'],7)
    def test_concurrent_reservation_and_persistence(self):
        ledger=CreditLedger.initialize(Path(self.tmp.name)/'parallel.db','test',10,used=7)
        def reserve(_):
            token = str(uuid4())
            ledger.issue(token, 'binding')
            try: ledger.reserve(1, approval_id=token, binding='binding'); return True
            except BudgetError: return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(reserve,range(2))),1)
        self.assertEqual(CreditLedger(ledger.path,'test').stats()['reserved_credits'],1)
        with self.assertRaises(BudgetError): CreditLedger(ledger.path,'other').reserve(1, approval_id='none', binding='binding')
    def test_auth_timeout_429_separate_no_key_in_errors(self):
        for code,exc in [('authentication',HTTPError('https://api.tavily.com/search',401,'fake-unit-test-secret',{},None)),
                         ('authentication',HTTPError('url',403,'secret',{},None)),
                         ('rate_limit',HTTPError('url',429,'secret',{},None)),('timeout',TimeoutError('fake-unit-test-secret'))]:
            with self.subTest(code=code):
                def transport(*args): raise exc
                before=self.ledger.stats()
                with self.assertRaises(TavilyError) as caught: self.approved_search(self.provider(transport))
                self.assertEqual(caught.exception.code,code)
                self.assertNotIn('fake-unit-test-secret',str(caught.exception))
                self.assertEqual(self.ledger.stats()['reserved_credits'],before['reserved_credits']+1)
    def test_invalid_responses_keep_reservation(self):
        for response in (None,{}, {'results':{}}, {'results':[{}]}, {'results':[{'title':'a','url':'bad','content':'b'}]},dict(FAKE,usage={'credits':'oops'})):
            with self.subTest(response=response):
                with self.assertRaises(TavilyError) as caught: self.approved_search(self.provider(lambda *args:response))
                self.assertEqual(caught.exception.code,'invalid_response')
        self.assertEqual(self.ledger.stats()['used_credits'],10)
    def test_missing_or_empty_usage_keeps_reservation_unsettled(self):
        for response in ({'results': []}, dict(FAKE, usage={})):
            with self.subTest(response=response):
                before = self.ledger.stats()
                with self.assertRaises(TavilyError) as caught:
                    self.approved_search(self.provider(lambda *args: response))
                self.assertEqual(caught.exception.code, 'usage_uncertain')
                after = self.ledger.stats()
                self.assertEqual(after['used_credits'], before['used_credits'])
                self.assertEqual(after['reserved_credits'], before['reserved_credits'] + 1)
                self.assertEqual(after['call_attempts'], before['call_attempts'] + 1)

    def test_fixed_safe_payload_and_key_redaction(self):
        def transport(payload,key,timeout):
            self.assertEqual(payload['search_depth'],'basic'); self.assertFalse(payload['auto_parameters'])
            self.assertFalse(payload['include_raw_content']); self.assertFalse(payload['include_answer'])
            self.assertNotIn(key,json.dumps(payload)); self.assertEqual(timeout,10)
            data=copy.deepcopy(FAKE); data['results'][0]['content']=key
            return data
        result=self.approved_search(self.provider(transport))
        self.assertNotIn('fake-unit-test-secret',json.dumps([r.to_dict() for r in result]))
    def test_unexpected_credit_usage_halts_following_calls(self):
        with self.assertRaises(TavilyError) as caught:
            self.approved_search(self.provider(lambda *a:dict(FAKE,usage={'credits':2})))
        self.assertEqual(caught.exception.code,'unexpected_usage')
        self.assertEqual(self.ledger.stats()['used_credits'],12)
        with self.assertRaises(BudgetError): self.approved_search(self.provider())

    def test_ui_disabled_and_fake_result_roundtrip(self):
        existing={p:p.read_bytes() for p in Path('data').glob('*.json')}
        source=app_source(self.tmp.name)
        app=AppTest.from_string(source).run()
        def click(label):
            next(b for b in app.button if b.label==label).click().run(); self.assertFalse(app.exception)
        app.text_input(key='topic').set_value('q').run(); next(w for w in app.selectbox if w.label == "검색 공급자").select('tavily').run()
        with patch('tavily_provider.live_search',side_effect=AssertionError('live')):
            with patch.dict(os.environ,{'TAVILY_ENABLE_NETWORK':'0'}): click('Tavily 검색 실행')
            self.assertTrue(app.error)
            with patch('research.get_search_provider',return_value=self.provider()):
                click('Tavily 검색 1회 승인')
                click('Tavily 검색 실행')
        self.assertEqual(app.session_state['sources'],[])
        self.assertFalse(any(r['status']=='verified' for r in app.session_state['verification']))
        click('새 작업 저장'); click('불러오기')
        self.assertEqual(app.session_state['common_search_results'][0]['provider'],'tavily')
        self.assertEqual(existing,{p:p.read_bytes() for p in Path('data').glob('*.json')})

if __name__=='__main__': unittest.main()
