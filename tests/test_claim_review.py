"""Synthetic local inputs only; no network or user files."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import claim_review as cr
from evidence_candidates import build_candidates
from manual_sources import make_source, text_hash
from source_provenance import save_provenance
from web_import import collect_preview, confirmed_source
from test_web_import import FakeFetcher, URL


def source(text='지원 금액은 100만원입니다.', title='자료 안내'):
    return make_source(title, '가상 기관', text=text)


class ClaimReviewTests(unittest.TestCase):
    def setUp(self):
        self.draft = '지원 금액은 100만원입니다.'
        self.sources = [source()]

    def test_sentence_offsets_and_duplicate_identity(self):
        draft = '  같은 문장입니다. 같은 문장입니다.\n끝입니다.'
        result = cr.review_claims(draft, [])
        self.assertEqual(len(result['sentences']), 3)
        self.assertEqual(len({s['sentence_id'] for s in result['sentences']}), 3)
        for s in result['sentences']:
            self.assertEqual(draft[s['start']:s['end']], s['text'])

    def test_reuses_v5_candidates_without_changes(self):
        expected = build_candidates(self.draft, self.sources, method='lexical_v5')
        actual = cr.review_claims(self.draft, self.sources)
        self.assertEqual([c['candidate'] for c in actual['sentences'][0]['candidates']],
                         expected['sentences'][0]['candidates']+expected['sentences'][0]['review_candidates'])
        self.assertTrue(all(c['source_link']['status']=='linked' for c in actual['sentences'][0]['candidates']))

    def test_context_stages_are_exact_nested_bounded_substrings(self):
        text = '머리말\n' + '배경' * 230 + '\n' + self.draft + '\n' + '부연' * 230
        rows = [source(text)]
        result = cr.review_claims(self.draft, rows)
        candidates = result['sentences'][0]['candidates']
        seed = next(c for c in candidates if c['candidate']['excerpt']==self.draft)
        windows = seed['contexts']
        self.assertEqual([c['stage'] for c in windows], [0, 1, 2])
        for c in windows:
            self.assertEqual(text[c['start']:c['end']], c['text'])
            self.assertLessEqual(len(c['text']), cr.MAX_WINDOW_CHARS)
            self.assertLessEqual(c['start'], seed['candidate']['start'])
            self.assertGreaterEqual(c['end'], seed['candidate']['end'])

    def test_context_at_file_edges_and_no_duplicate_windows(self):
        c = cr.review_claims(self.draft,self.sources)['sentences'][0]['candidates'][0]
        self.assertEqual(len(c['contexts']),1)
        self.assertEqual(c['contexts'][0]['start'],0)
        self.assertEqual(c['contexts'][0]['end'],len(self.draft))

    def test_no_candidate_never_invents_context(self):
        result=cr.review_claims('해양 생태계를 연구합니다.',self.sources)
        self.assertEqual(result['sentences'][0]['candidates'],[])
        self.assertTrue(any('후보 없음' in r for r in result['sentences'][0]['reasons']))

    def test_source_missing_changed_hash_and_tampered_excerpt(self):
        sentence=build_candidates(self.draft,self.sources,method='lexical_v5')['sentences'][0]
        seed=(sentence['candidates']+sentence['review_candidates'])[0]
        self.assertEqual(cr.check_source_link(seed,[])['status'],'missing_source')
        changed=deepcopy(self.sources)
        changed[0]['text']+='추가'; changed[0]['sha256']=text_hash(changed[0]['text'])
        self.assertEqual(cr.check_source_link(seed,changed)['status'],'source_changed')
        changed[0]['sha256']='0'*64
        self.assertEqual(cr.check_source_link(seed,changed)['status'],'invalid_source_hash')
        for updates in ({'excerpt':'변조'}, {'start':True}, {'end':99999}, {'start':-1}):
            with self.subTest(updates=updates):
                self.assertEqual(cr.check_source_link(dict(seed,**updates),self.sources)['status'],'excerpt_mismatch')

    def test_equal_values_never_verify_or_allow_publication(self):
        result=cr.review_claims(self.draft,self.sources)
        sentence=result['sentences'][0]
        self.assertEqual(result['status'],'needs_review')
        self.assertIs(result['publication_ready'],False)
        self.assertEqual(sentence['status'],'needs_review')
        review=sentence['candidates'][0]['numeric_review']
        self.assertEqual(review['differences'],[])
        self.assertEqual(review['status'],'needs_review')
        self.assertNotIn('"verified"',json.dumps(result))

    def test_numeric_difference_and_cross_source_conflict_no_winner(self):
        rows=self.sources+[source('지원 금액은 80만원입니다.')]
        result=cr.review_claims(self.draft,rows)['sentences'][0]
        self.assertTrue(result['source_conflicts'])
        self.assertTrue(any(c['numeric_review']['status']=='suspected_mismatch' for c in result['candidates']))
        self.assertTrue(any('자동 선택하지' in r for r in result['reasons']))
        self.assertNotIn('selected_source_id',result)

    def test_incomparable_businesses_are_not_numeric_conflicts(self):
        rows=[source('가상햇살사업 지원 금액은 100만원입니다.','가상햇살사업 안내'),
              source('가상바다사업 지원 금액은 80만원입니다.','가상바다사업 안내')]
        result=cr.review_claims('가상햇살사업 지원 금액은 100만원입니다.',rows,'가상햇살사업 안내')
        self.assertEqual(result['sentences'][0]['source_conflicts'],[])

    def assert_context_review_only(self, result):
        self.assertEqual(result['status'], 'needs_review')
        self.assertIs(result['publication_ready'], False)
        sentence = result['sentences'][0]
        self.assertEqual(sentence['status'], 'needs_review')
        self.assertEqual(sentence['label'], '추가 확인 필요')
        self.assertNotIn('selected_source_id', sentence)
        for conflict in sentence['source_conflicts']:
            self.assertEqual(conflict['numeric_review']['status'], 'suspected_mismatch')
        return sentence

    def test_business_names_only_in_context_can_produce_suspicion_not_confirmed_conflict(self):
        # Characterize a known false alarm: bare amount seeds omit distinct names.
        rows = [source('가상햇살사업 안내\n지원 금액은 100만원입니다.', '가상햇살사업 안내'),
                source('가상바다사업 안내\n지원 금액은 80만원입니다.', '가상바다사업 안내')]
        sentence = self.assert_context_review_only(cr.review_claims(self.draft, rows))
        self.assertTrue(sentence['source_conflicts'])
        for candidate in sentence['candidates']:
            self.assertNotIn('사업', candidate['candidate']['excerpt'])
            self.assertIn('사업', candidate['contexts'][-1]['text'])
        # The existing comparator abstains when the distinct names are present.
        wider = [c['contexts'][-1]['text'] for c in sentence['candidates']]
        self.assertEqual(cr.assess_numbers(*wider)['status'], 'needs_review')

    def test_same_business_different_period_target_or_condition_remains_unconfirmed(self):
        for left, right in [('2025년 안내', '2026년 안내'),
                            ('청년 대상 안내', '고령자 대상 안내'),
                            ('기본 조건 안내', '추가 조건 안내')]:
            with self.subTest(context=(left, right)):
                rows = [source('가상햇살사업 '+left+'\n지원 금액은 100만원입니다.'),
                        source('가상햇살사업 '+right+'\n지원 금액은 80만원입니다.')]
                sentence = self.assert_context_review_only(cr.review_claims(self.draft, rows))
                # Seed-only difference is not a finding that the scopes are equal.
                self.assertTrue(sentence['source_conflicts'])
                self.assertTrue(any(left in c['contexts'][-1]['text'] for c in sentence['candidates']))
                self.assertTrue(any(right in c['contexts'][-1]['text'] for c in sentence['candidates']))

    def test_equal_amount_across_different_businesses_does_not_establish_agreement(self):
        rows = [source('가상햇살사업 안내\n'+self.draft, '가상햇살사업 안내'),
                source('가상바다사업 안내\n'+self.draft, '가상바다사업 안내')]
        sentence = self.assert_context_review_only(cr.review_claims(self.draft, rows))
        self.assertEqual(len(sentence['candidates']), 2)
        self.assertEqual(sentence['source_conflicts'], [])
        self.assertTrue(all(c['numeric_review']['status']=='needs_review' for c in sentence['candidates']))

    def test_conditional_seed_can_defer_numeric_difference_without_clearing_review(self):
        rows = [source('조건에 따라 지원 금액은 100만원입니다.'),
                source('조건에 따라 지원 금액은 80만원입니다.')]
        sentence = self.assert_context_review_only(cr.review_claims(self.draft, rows))
        self.assertEqual(len(sentence['candidates']), 2)
        # Current numeric rules abstain; an empty conflict list is NOT no-conflict proof.
        self.assertEqual(sentence['source_conflicts'], [])
        self.assertTrue(all(c['numeric_review']['status']=='needs_review' for c in sentence['candidates']))

    def test_deterministic_detached_input_and_result(self):
        before=deepcopy(self.sources)
        a=cr.review_claims(self.draft,self.sources)
        self.assertEqual(a,cr.review_claims(self.draft,self.sources))
        self.assertEqual(self.sources,before)
        a['sentences'][0]['candidates'][0]['candidate']['excerpt']='다름'
        self.assertEqual(self.sources,before)
        self.assertNotEqual(a,cr.review_claims(self.draft,self.sources))

    def test_stale_draft_title_source_metadata_and_algorithm_rejected(self):
        result=cr.review_claims(self.draft,self.sources,'제목')
        self.assertEqual(cr.validate_review(result,self.draft,self.sources,'제목'),result)
        changed=deepcopy(self.sources);changed[0]['publisher']='다른 기관'
        for draft,rows,title in [(self.draft+' 추가',self.sources,'제목'),
                                 (self.draft,self.sources,'다른 제목'),(self.draft,changed,'제목')]:
            with self.assertRaises(cr.ClaimReviewError):cr.validate_review(result,draft,rows,title)
        result['algorithm']='claim_review_future'
        with self.assertRaises(cr.ClaimReviewError):cr.validate_review(result,self.draft,self.sources,'제목')

    def test_tampered_result_rejected(self):
        for key in ('publication_ready','version'):
            result=cr.review_claims(self.draft,self.sources)
            result[key]=True
            with self.assertRaises(cr.ClaimReviewError):cr.validate_review(result,self.draft,self.sources)
        result=cr.review_claims(self.draft,self.sources)
        result['sentences'][0]['candidates'][0]['contexts'][0]['text']='변조'
        with self.assertRaises(cr.ClaimReviewError):cr.validate_review(result,self.draft,self.sources)

    def test_repeated_validation_computes_once_and_never_trusts_the_given_result(self):
        cr._expected_text.cache_clear()
        result=cr.review_claims(self.draft,self.sources,'제목')
        with patch.object(cr,'review_claims',wraps=cr.review_claims) as compute:
            first=cr.validate_review(result,self.draft,self.sources,'제목')
            first['sentences'][0]['candidates'][0]['candidate']['excerpt']='변조'
            self.assertEqual(cr.validate_review(result,self.draft,self.sources,'제목'),result)
            for bad in (first,dict(result,publication_ready=True),dict(result,publication_ready=0)):
                with self.assertRaises(cr.ClaimReviewError):cr.validate_review(bad,self.draft,self.sources,'제목')
            self.assertEqual(compute.call_count,1)
            changed=deepcopy(self.sources);changed[0]['publisher']='다른 기관'
            with self.assertRaises(cr.ClaimReviewError):cr.validate_review(result,self.draft,changed,'제목')
            self.assertEqual(compute.call_count,2)
        broken=deepcopy(self.sources);broken[0]['sha256']='0'*64
        with self.assertRaises(cr.ClaimReviewError):cr.validate_review(result,self.draft,broken,'제목')

    def test_invalid_input_rejected_without_mutation(self):
        for draft,rows,title in [(None,[],''),('',{},''),('',[],None),('',[{'text':'secret'}],'')]:
            with self.assertRaises(cr.ClaimReviewError):cr.review_claims(draft,rows,title)
        rows=deepcopy(self.sources);rows[0]['sha256']='0'*64;before=deepcopy(rows)
        with self.assertRaises(cr.ClaimReviewError):cr.review_claims(self.draft,rows)
        self.assertEqual(rows,before)

    def test_input_and_search_budgets_before_candidate_search(self):
        for name,value in [('MAX_DRAFT_CHARS',1),('MAX_CLAIM_CHARS',1),('MAX_SOURCES',0),
                           ('MAX_SOURCE_CHARS',1),('MAX_METADATA_CHARS',1),('MAX_SENTENCES',0),
                           ('MAX_PASSAGES',0),('MAX_SEARCH_PAIRS',0)]:
            with self.subTest(limit=name), patch.object(cr,name,value), patch.object(cr,'build_candidates') as build:
                with self.assertRaises(cr.ClaimReviewLimitError):cr.review_claims(self.draft,self.sources)
                build.assert_not_called()

    def test_output_and_conflict_budgets_fail_closed(self):
        for name,value in [('MAX_CANDIDATES',0),('MAX_CONTEXT_CHARS',1),('MAX_WINDOW_CHARS',1),
                           ('MAX_CONFLICT_PAIRS',0)]:
            with self.subTest(limit=name),patch.object(cr,name,value):
                with self.assertRaises(cr.ClaimReviewLimitError):
                    cr.review_claims(self.draft,self.sources+[source('지원 금액은 80만원입니다.')])

    def test_search_pair_limit_real_boundary(self):
        # Exact 200 sentences * 100 passages passes preflight (no lexical match).
        rows=[source(('가상 자료\n')*100)]
        result=cr.review_claims(('해양 문장\n')*200,rows)
        self.assertEqual(len(result['sentences']),200)
        rows=[source(('가상 자료\n')*101)]
        with self.assertRaises(cr.ClaimReviewLimitError):cr.review_claims(('해양 문장\n')*200,rows)

    def test_pure_path_has_no_disk_provenance_calls(self):
        with patch('source_provenance.lookup_provenance',side_effect=AssertionError('must not read')):
            cr.review_claims(self.draft,self.sources)


class ClaimProvenanceTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)
        with patch('web_import.get_document_fetcher',return_value=FakeFetcher(self.root/'data/private/documents')):
            self.preview=collect_preview(URL,self.root,enabled=True)
        self.row=confirmed_source(self.preview,URL,self.preview.title,'가상 기관',self.preview.text,True)
        save_provenance(self.root,self.preview,self.row)

    def test_optional_lookup_is_read_only_and_has_no_paths(self):
        before={p:p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(cr.check_web_provenance(self.row,project_root=self.root),{'status':'unchanged'})
        self.assertEqual(before,{p:p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_manual_absence_is_normal_and_distinct_from_damage(self):
        self.assertEqual(cr.check_web_provenance(source(),project_root=self.root),{'status':'not_available'})
        raw=Path(self.preview.storage_path);original=raw.read_bytes()
        raw.write_bytes(original+b'changed')
        self.assertEqual(cr.check_web_provenance(self.row,project_root=self.root),
                         {'status':'error','code':'raw_hash_mismatch'})
        raw.unlink()
        self.assertEqual(cr.check_web_provenance(self.row,project_root=self.root),
                         {'status':'error','code':'missing_file'})

    def test_url_reference_change_is_not_an_intact_original_link(self):
        changed=deepcopy(self.row);changed['url']='https://example.com/different'
        self.assertEqual(cr.check_web_provenance(changed,project_root=self.root),
                         {'status':'reference_mismatch'})

    def test_modified_registration_is_distinct_from_bad_source_hash(self):
        changed=deepcopy(self.row);changed['text']='수정된 가상 원문';changed['sha256']=text_hash(changed['text'])
        self.assertEqual(cr.check_web_provenance(changed,project_root=self.root)['status'],'modified_since_registration')
        changed['sha256']='0'*64
        self.assertEqual(cr.check_web_provenance(changed,project_root=self.root)['status'],'invalid_source')
