"""One-shot opt-in tests: fake transport/HTTP and temporary synthetic originals."""
from openai_budget_fixture import use_budget, approved
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from urllib.error import URLError

from claim_review import review_claims
from manual_sources import text_hash
import openai_review as api
from semantic_review import SemanticReviewError
from source_provenance import save_provenance
from web_import import collect_preview, confirmed_source
from test_web_import import FakeFetcher, URL
from test_semantic_review import fixture, response_data, envelope, DRAFT, MODEL

ENV={'OPENAI_API_KEY':'FAKE-PRIVATE-KEY-DO-NOT-LOG','OPENAI_REVIEW_MODEL':MODEL}


class ReviewAPITests(unittest.TestCase):
    def setUp(self):
        self.budget = use_budget(self)
        self.env=patch.dict(os.environ,ENV);self.env.start();self.addCleanup(self.env.stop)
        self.review,self.rows,self.selection=fixture()
        self.prepared=self.prepare()

    def prepare(self,**kw):
        return api.prepare_review(self.review,DRAFT,self.rows,selections=self.selection,**kw)

    def run_review(self,**kw):
        defaults = dict(allow_network=True, consent_revision=self.prepared['request_revision'],
                        permit=approved(self.budget, 'review', self.prepared['body']))
        defaults.update(kw)
        return api.run_review(self.review,DRAFT,self.rows,selections=self.selection,**defaults)

    def test_default_deny_missing_or_stale_consent_no_posts(self):
        with patch('openai_review.post_response') as post:
            for kw in ({'allow_network':False},{'allow_network':1},{'consent_revision':None},{'consent_revision':'0'*64}):
                with self.assertRaises(SemanticReviewError):self.run_review(**kw)
            post.assert_not_called()

    def test_model_context_prompt_and_current_input_changes_block_before_post(self):
        with patch('openai_review.post_response') as post:
            with patch.dict(os.environ,{'OPENAI_REVIEW_MODEL':'gpt-6-luna'}):
                with self.assertRaises(SemanticReviewError):self.run_review()
            with self.assertRaises(SemanticReviewError):self.run_review(context_radius=400)
            changed=deepcopy(self.rows);changed[0]['text']+='변경';changed[0]['sha256']=text_hash(changed[0]['text'])
            with self.assertRaises(SemanticReviewError):
                api.run_review(self.review,DRAFT,changed,selections=self.selection,allow_network=True,
                               consent_revision=self.prepared['request_revision'])
            with patch('semantic_review.INSTRUCTIONS','다른 지시'):
                with self.assertRaises(SemanticReviewError):self.run_review()
            post.assert_not_called()

    def test_missing_or_unsupported_model_no_fallback_and_missing_key(self):
        with patch('openai_review.post_response') as post:
            for model in ('','unsupported'):
                with patch.dict(os.environ,{'OPENAI_REVIEW_MODEL':model,'OPENAI_MODEL':MODEL}):
                    with self.assertRaises(SemanticReviewError):self.run_review()
            for key in ('','bad\nkey'):
                with patch.dict(os.environ,{'OPENAI_API_KEY':key}):
                    with self.assertRaises(SemanticReviewError):self.run_review()
            post.assert_not_called()

    def test_success_single_call_safe_local_flags_and_no_state_mutation(self):
        before=deepcopy((self.review,self.rows,self.selection))
        with patch('openai_review.post_response',return_value=envelope(response_data(self.prepared))) as post:
            result=self.run_review()
            self.assertEqual(post.call_count,1)
            self.assertEqual(post.call_args.args[0],self.prepared['body'])
            self.assertNotIn(ENV['OPENAI_API_KEY'],post.call_args.args[0].decode())
            self.assertEqual(result['execution'],'ai_assisted')
            self.assertIs(result['publication_ready'],False)
        self.assertEqual((self.review,self.rows,self.selection),before)

    def test_errors_timeouts_refusal_and_bad_responses_are_atomic_safe_no_retry(self):
        before=deepcopy((self.review,self.rows,self.selection))
        for failure in (TimeoutError(ENV['OPENAI_API_KEY']),URLError(TimeoutError(ENV['OPENAI_API_KEY'])),
                        URLError(ENV['OPENAI_API_KEY']),RuntimeError(ENV['OPENAI_API_KEY']),
                        b'bad',b'{}',envelope(dict(verified=True))):
            kwargs={'side_effect':failure} if isinstance(failure,Exception) else {'return_value':failure}
            with self.subTest(kind=type(failure).__name__),patch('openai_review.post_response',**kwargs) as post:
                with self.assertRaises(SemanticReviewError) as caught:self.run_review()
                self.assertNotIn(ENV['OPENAI_API_KEY'],str(caught.exception))
                self.assertNotIn(DRAFT,str(caught.exception))
                self.assertEqual(post.call_count,1)
                self.assertEqual((self.review,self.rows,self.selection),before)

    def test_invalid_utf8_via_run_review_is_safe_single_call_and_preserves_inputs(self):
        import traceback
        before=deepcopy((self.review,self.rows,self.selection))
        for raw in (b'\xff',b'\xe3\x81',b'FAKE-PRIVATE-RESPONSE\xff'):
            with self.subTest(raw_length=len(raw)),patch('openai_review.post_response',return_value=raw) as post:
                with self.assertRaises(SemanticReviewError) as caught:self.run_review()
                error=caught.exception
                self.assertIs(type(error),SemanticReviewError)
                self.assertEqual(str(error),'AI 의미 대조 응답 처리에 실패했습니다.')
                self.assertIsNone(error.__cause__)
                self.assertTrue(error.__suppress_context__)
                displayed=''.join(traceback.format_exception(type(error),error,error.__traceback__))
                self.assertNotIn('UnicodeDecodeError',displayed)
                self.assertNotIn('FAKE-PRIVATE-RESPONSE',displayed)
                self.assertNotIn(ENV['OPENAI_API_KEY'],displayed)
                self.assertEqual(post.call_count,1)
                self.assertEqual((self.review,self.rows,self.selection),before)

    def test_input_changed_during_call_discards_response(self):
        def transport(body,key):
            self.rows[0]['publisher']='다른 가상 기관'
            return envelope(response_data(self.prepared))
        with patch('openai_review.post_response',side_effect=transport) as post:
            with self.assertRaises(SemanticReviewError):self.run_review()
            self.assertEqual(post.call_count,1)

    def test_no_candidates_returns_local_result_without_key_or_network(self):
        review,rows,selection=fixture(draft='해양 생태계를 연구합니다.')
        p=api.prepare_review(review,'해양 생태계를 연구합니다.',rows,selections=selection)
        with patch('openai_review.post_response') as post,patch.dict(os.environ,{'OPENAI_API_KEY':''}):
            result=api.run_review(review,'해양 생태계를 연구합니다.',rows,selections=selection,
                                  allow_network=True,consent_revision=p['request_revision'],
                                 permit=approved(self.budget, 'review', p['body']))
            self.assertEqual(result['execution'],'local_only')
            self.assertEqual(result['local_results'][0]['outcome'],'insufficient_evidence')
            post.assert_not_called()

    def test_fake_http_uses_fixed_url_no_redirect_and_bounded_read(self):
        opener=MagicMock();opener.open.return_value.__enter__.return_value.read.return_value=envelope(response_data(self.prepared))
        with patch('openai_transport.request.build_opener',return_value=opener) as factory:
            result=self.run_review()
            self.assertFalse(result['publication_ready'])
            self.assertEqual(opener.open.call_count,1)
            req=opener.open.call_args.args[0]
            self.assertEqual(req.full_url,'https://api.openai.com/v1/responses')
            self.assertEqual(req.headers['Authorization'],'Bearer '+ENV['OPENAI_API_KEY'])
            self.assertIsNone(factory.call_args.args[0].redirect_request(None,None,302,'',{},'https://invalid.example'))
            opener.open.return_value.__enter__.return_value.read.assert_called_once_with(256*1024+1)

    def test_shared_http_oversize_is_safe_and_single_call(self):
        opener=MagicMock();opener.open.return_value.__enter__.return_value.read.return_value=b'x'*(256*1024+1)
        with patch('openai_transport.request.build_opener',return_value=opener):
            with self.assertRaises(SemanticReviewError):self.run_review()
            self.assertEqual(opener.open.call_count,1)


class ReviewProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.budget = use_budget(self)
        env=patch.dict(os.environ,ENV);env.start();self.addCleanup(env.stop)
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)
        with patch('web_import.get_document_fetcher',return_value=FakeFetcher(self.root/'data/private/documents')):
            preview=collect_preview(URL,self.root,enabled=True)
        self.preview=preview
        self.row=confirmed_source(preview,URL,preview.title,'가상 기관',preview.text,True)
        save_provenance(self.root,preview,self.row)
        self.draft=preview.text
        self.rows=[self.row];self.review=review_claims(self.draft,self.rows)
        self.selection={s['sentence_id']:[c['candidate']['candidate_id'] for c in s['candidates'][:1]] for s in self.review['sentences'][:1]}

    def prepare(self,**kw):
        return api.prepare_review(self.review,self.draft,self.rows,selections=self.selection,**kw)

    def test_explicit_provenance_intact_manual_absence_and_modified_flags(self):
        before={p:p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        p=self.prepare(provenance_root=self.root)
        self.assertEqual(p['input']['claims'][0]['candidates'][0]['provenance_status'],'unchanged')
        self.assertEqual(before,{p:p.read_bytes() for p in self.root.rglob('*') if p.is_file()})
        changed=deepcopy(self.row);changed['text']+='\n추가 원문';changed['sha256']=text_hash(changed['text'])
        review=review_claims(self.draft,[changed])
        sel={s['sentence_id']:[c['candidate']['candidate_id'] for c in s['candidates'][:1]] for s in review['sentences'][:1]}
        p=api.prepare_review(review,self.draft,[changed],selections=sel,provenance_root=self.root)
        with patch('openai_review.post_response',return_value=envelope(response_data(p))):
            result=api.run_review(review,self.draft,[changed],selections=sel,provenance_root=self.root,
                                 allow_network=True,consent_revision=p['request_revision'],
                                 permit=approved(self.budget, 'review', p['body']))
        self.assertEqual(result['source_observations'][changed['source_id']],'modified_since_registration')
        review,rows,selection=fixture()
        manual=api.prepare_review(review,DRAFT,rows,selections=selection,provenance_root=self.root)
        self.assertTrue(all(c['provenance_status']=='not_available' for s in manual['input']['claims'] for c in s['candidates']))

    def test_confirmed_missing_damaged_or_url_mismatch_blocks_before_post(self):
        with patch('openai_review.post_response') as post:
            raw=Path(self.preview.storage_path);raw.write_bytes(raw.read_bytes()+b'changed')
            with self.assertRaises(SemanticReviewError):self.prepare(provenance_root=self.root)
            raw.unlink()
            with self.assertRaises(SemanticReviewError):self.prepare(provenance_root=self.root)
            # URL mismatch also fails closed without modifying registration data.
            with patch('openai_review.check_web_provenance',return_value={'status':'reference_mismatch'}):
                with self.assertRaises(SemanticReviewError):self.prepare(provenance_root=self.root)
            post.assert_not_called()

    def test_default_does_not_open_originals_and_damaged_since_consent_is_blocked(self):
        p=self.prepare(provenance_root=self.root)
        Path(self.preview.storage_path).unlink()
        with patch('openai_review.post_response') as post:
            with self.assertRaises(SemanticReviewError):
                api.run_review(self.review,self.draft,self.rows,selections=self.selection,provenance_root=self.root,
                               allow_network=True,consent_revision=p['request_revision'],
                                 permit=approved(self.budget, 'review', p['body']))
            post.assert_not_called()
        with patch('openai_review.check_web_provenance',side_effect=AssertionError('no disk access')):
            self.prepare()
