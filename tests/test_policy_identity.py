import copy
import json
from pathlib import Path
import tempfile
import unittest

from dataset_test_support import SYNTHETIC_POLICY_LF_SHA256, normalized_dataset_sha256

from streamlit.testing.v1 import AppTest
from app_test_support import app_source, prepared_app
from policy_identity import candidate_gate, identity, names
from evidence_candidates import build_candidates, select_candidate, validate_book
from evaluate_offline import DATASET, compare_results, evaluate_dataset, offline
from manual_sources import make_source


class IdentityTests(unittest.TestCase):
    def test_same_literal_name_and_whitespace(self):
        result = identity('푸른 마을지원 금액은 100만원입니다.', '푸른마을지원 금액은 50만원입니다.')
        self.assertEqual(result['status'], 'same_literal')
        self.assertTrue(candidate_gate('푸른마을지원 지원 금액은 100만원입니다.',
                                       '푸른마을지원 지원 금액은 50만원입니다.')['allowed'])

    def test_different_names_excluded_even_with_exact_numbers(self):
        for left, right in [('A사업 지원금은 50만원입니다.', 'B사업 지원금은 50만원입니다.'),
                            ('푸른마을지원 신청 대상은 만 19세입니다.', '붉은마을지원 신청 대상은 만 19세입니다.'),
                            ('푸른마을지원 신청 기간은 5월입니다.', '푸른마을문화제 신청 기간은 5월입니다.')]:
            with self.subTest(left=left):
                self.assertFalse(candidate_gate(left, right)['allowed'])

    def test_quoted_names_explicit_suffix_and_no_alias_inference(self):
        self.assertEqual(names('「푸른 꿈」 사업의 지급액은 10만원입니다.'), ['푸른꿈사업'])
        self.assertEqual(identity('「푸른꿈」사업 지원 금액', '푸른꿈사업 지원 금액')['status'], 'same_literal')
        self.assertFalse(candidate_gate('푸른꿈지원 지원금은 50만원입니다.', '푸꿈지원 지원금은 50만원입니다.')['allowed'])

    def test_missing_one_name_or_conflicting_titles_abstain(self):
        self.assertEqual(identity('푸른꿈사업 지원금', '지원금은 50만원')['status'], 'uncertain')
        self.assertFalse(candidate_gate('푸른꿈사업 지원금', '지원금은 50만원')['allowed'])
        check = candidate_gate('푸른꿈사업 지원금', '푸른꿈사업 지원금', '', '붉은꿈사업 안내')
        self.assertFalse(check['allowed'])
        self.assertEqual(check['identity']['status'], 'uncertain')

    def test_additional_program_suffixes_do_not_share_numeric_evidence(self):
        for suffix in ('공제', '연금', '보험', '장려금', '보조금', '바우처', '정책'):
            with self.subTest(suffix=suffix):
                check = candidate_gate('푸른꿈' + suffix + ' 지원 금액은 50만원입니다.',
                                       '붉은꿈' + suffix + ' 지원 금액은 50만원입니다.')
                self.assertFalse(check['allowed'])
        self.assertEqual(names('가상 평가 전용 자료 — 실제 정책 아님'), [])

    def test_title_fallback_does_not_override_conflicting_excerpt(self):
        check = candidate_gate('푸른꿈사업 지원 금액은 100만원입니다.', '지원 금액은 50만원입니다.', '', '푸른꿈사업 안내')
        self.assertTrue(check['allowed'])
        self.assertFalse(candidate_gate('푸른꿈사업 지원 금액은 100만원입니다.', '붉은꿈사업 지원 금액은 50만원입니다.', '', '푸른꿈사업 안내')['allowed'])

    def test_multiple_names_are_uncertain(self):
        result = identity('A사업 및 B사업 지원금', 'A사업 지원금')
        self.assertEqual(result['status'], 'uncertain')

    def test_different_items_or_only_entity_and_number_abstain(self):
        self.assertFalse(candidate_gate('푸른꿈사업 신청 기간은 5월입니다.', '푸른꿈사업 지급 기간은 5월입니다.')['allowed'])
        self.assertFalse(candidate_gate('푸른꿈사업 수치는 100입니다.', '푸른꿈사업 수치는 50입니다.')['allowed'])

    def test_same_name_does_not_make_unrelated_fact_evidence(self):
        self.assertFalse(candidate_gate('푸른꿈사업 해외 체류자를 허용합니다.', '푸른꿈사업 신청 기간은 5월입니다.')['allowed'])
        self.assertTrue(candidate_gate('푸른꿈사업 선정 인원은 100명입니다.', '푸른꿈사업 선정 인원은 50명입니다.')['allowed'])

    def test_unnamed_candidates_never_claim_policy_identity(self):
        check = candidate_gate('지원 금액은 100만원입니다.', '지원 금액은 50만원입니다.')
        self.assertTrue(check['allowed'])
        self.assertEqual(check['identity']['status'], 'unnamed')

    def test_v1_v2_unchanged_and_v3_identity_is_not_in_candidate_id(self):
        sources = [make_source('자료', '기관', text='푸른꿈사업 지원금은 50만원입니다.')]
        claim = '푸른꿈사업 지원금은 100만원입니다.'
        old = build_candidates(claim, sources, method='lexical_v2')
        new = build_candidates(claim, sources)
        self.assertEqual(old['sentences'][0]['candidates'][0]['candidate_id'], new['sentences'][0]['candidates'][0]['candidate_id'])
        self.assertNotIn('policy_identity', old['sentences'][0]['candidates'][0])
        for method in ('lexical_v1', 'lexical_v2', 'lexical_v3'):
            book = build_candidates(claim, sources, method=method)
            selected = select_candidate(book, book['sentences'][0]['sentence_id'], book['sentences'][0]['candidates'][0]['candidate_id'])
            validate_book(selected, claim, sources)
        bad = copy.deepcopy(new)
        bad['sentences'][0]['candidates'][0]['policy_identity']['identity']['status'] = 'different'
        with self.assertRaises(ValueError):
            validate_book(bad, claim, sources)

    def test_mock_contract_still_rejected(self):
        from research import search_for_app
        with self.assertRaises(ValueError):
            build_candidates('푸른꿈사업 지원금 50만원', search_for_app('주제'))

    def test_comparison_reports_lost_gold_and_unchanged_numeric_pairs(self):
        data = json.loads(DATASET.read_text(encoding='utf-8'))
        self.assertEqual(normalized_dataset_sha256(DATASET.read_bytes()), SYNTHETIC_POLICY_LF_SHA256)
        with offline():
            old = evaluate_dataset(data, 'lexical_v2')
            new = evaluate_dataset(data, 'lexical_v3')
        comparison = compare_results(old, new)
        # Compare prediction pairs, not only the aggregate metrics.
        self.assertEqual([r['numeric_pairs'] for r in old['cases']], [r['numeric_pairs'] for r in new['cases']])
        self.assertEqual(sum(old['overall']['numeric_confusion'].values()), 82)
        self.assertTrue(comparison['lost_previously_retrieved_gold'])
        self.assertTrue(comparison['gold_rejected_by_gate'])
        self.assertLess(new['overall']['no_evidence_false_positive_rate']['value'], old['overall']['no_evidence_false_positive_rate']['value'])
        self.assertTrue(any(r['case_id'] == 'F049' for r in comparison['improved_cases']))
        original = json.loads(Path('evaluation/results/v1/report.json').read_text(encoding='utf-8'))
        self.assertEqual(old['overall'], original['overall'])
        self.assertEqual([r['retrieved'] for r in old['cases']], [r['retrieved'] for r in original['cases']])


class IdentityAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.code = app_source(self.root)
        self.app = prepared_app(self.code, manual_new_title='등록 자료', manual_new_publisher='출처', manual_new_text='붉은꿈사업 지원 금액은 50만원입니다.', draft='푸른꿈사업 지원 금액은 50만원입니다.')
        self.click('자료 등록')

    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def test_different_policy_returns_none_and_roundtrips(self):
        self.click('근거 후보 탐색')
        self.assertEqual(self.app.session_state['evidence_candidates']['sentences'][0]['candidates'], [])
        self.assertTrue(any(i.value == '근거 후보 없음' for i in self.app.info))
        self.click('새 작업 저장')
        self.click('불러오기')
        self.assertEqual(self.app.session_state['evidence_candidates']['sentences'][0]['candidates'], [])
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_v2_selection_roundtrip_warns_and_research_invalidates(self):
        draft = self.app.session_state['draft']
        sources = self.app.session_state['manual_sources']
        old = build_candidates(draft, sources, method='lexical_v2')
        old = select_candidate(old, old['sentences'][0]['sentence_id'], old['sentences'][0]['candidates'][0]['candidate_id'])
        self.app.session_state['evidence_candidates'] = old
        self.app.run()
        self.click('원고 재검증')
        self.app.checkbox(key='approval').check().run()
        self.click('새 작업 저장')
        self.app = AppTest.from_string(self.code).run()
        self.click('불러오기')
        self.assertEqual(self.app.session_state['evidence_candidates'], old)
        self.assertTrue(self.app.session_state['approval'])
        self.assertTrue(any(w.value.startswith('현재 기준 관련성 낮음') for w in self.app.warning))
        self.click('근거 후보 탐색')
        self.assertEqual(self.app.session_state['evidence_candidates']['selections'], {})
        self.assertFalse(self.app.session_state['approval'])
        self.assertIsNone(self.app.session_state['checked'])
        self.assertFalse(self.app.session_state['publication_ready'])


if __name__ == '__main__':
    unittest.main()
