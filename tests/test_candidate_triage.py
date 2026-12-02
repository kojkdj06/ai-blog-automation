import copy
import json
from pathlib import Path
import tempfile
import unittest

from dataset_test_support import SYNTHETIC_POLICY_LF_SHA256, normalized_dataset_sha256

from streamlit.testing.v1 import AppTest
from app_test_support import app_source, prepared_app
from evidence_candidates import build_candidates, select_candidate, validate_book
from policy_identity import classify_candidate
from manual_sources import make_source
from evaluate_offline import DATASET, evaluate_dataset, metrics, offline


class TriageTests(unittest.TestCase):
    def test_different_explicit_names_and_items_remain_excluded(self):
        for a, b in [('푸른꿈사업 지원금 50만원', '붉은꿈사업 지원금 50만원'),
                     ('푸른꿈사업 신청 기간은 5월입니다.', '푸른꿈사업 지급 기간은 5월입니다.'),
                     ('푸른꿈사업 신청 인원은 100명입니다.', '푸른꿈사업 선정 인원은 100명입니다.')]:
            self.assertEqual(classify_candidate(a, b)['status'], 'excluded')

    def test_omitted_name_and_unnamed_are_review_only(self):
        for a, b in [('푸른꿈사업 지원금은 100만원입니다.', '지원금은 50만원입니다.'),
                     ('지원 금액은 100만원입니다.', '지원 금액은 50만원입니다.')]:
            result = classify_candidate(a, b)
            self.assertEqual(result['status'], 'review_only')
            self.assertTrue(result['reason'])

    def test_abbreviation_and_punctuation_are_not_automatically_same(self):
        for a, b in [('푸른꿈지원 지원 금액', '푸꿈지원 지원 금액'),
                     ('푸른-꿈사업 지원 금액', '푸른꿈사업 지원 금액'),
                     ('푸른꿈사업 약칭 지원 금액', '청약지원 지원 금액')]:
            self.assertEqual(classify_candidate(a, b)['status'], 'review_only')

    def test_relative_date_is_review_not_general(self):
        check = classify_candidate('푸른꿈사업 신청은 다음 달 말까지 가능합니다.',
                                   '푸른꿈사업 신청 마감은 2027년 4월 30일입니다.')
        self.assertEqual(check['status'], 'review_only')
        self.assertIn('상대 날짜', check['reason'])

    def test_same_policy_applicant_count_is_general_without_numeric_promotion(self):
        check = classify_candidate('푸른꿈사업 신청 인원은 100명입니다.', '푸른꿈사업 신청 인원은 80명입니다.')
        self.assertEqual(check['status'], 'related')
        self.assertNotIn('verified', check)

    def book(self):
        sources = [make_source('자료', '기관', text=t) for t in
                   ('푸른꿈사업 지원금은 50만원입니다.', '지원금은 50만원입니다.', '붉은꿈사업 지원금은 50만원입니다.')]
        return build_candidates('푸른꿈사업 지원금은 100만원입니다.', sources, method='lexical_v4'), sources

    def test_pools_disjoint_and_review_cannot_be_selected(self):
        book, sources = self.book()
        sentence = book['sentences'][0]
        for pool in ('candidates', 'review_candidates', 'excluded_candidates'):
            self.assertEqual(len(sentence[pool]), 1)
        ids = [sentence[p][0]['candidate_id'] for p in ('candidates', 'review_candidates', 'excluded_candidates')]
        self.assertEqual(len(set(ids)), 3)
        for cid in ids[1:]:
            with self.assertRaises(ValueError):
                select_candidate(book, sentence['sentence_id'], cid)
        chosen = select_candidate(book, sentence['sentence_id'], ids[0])
        validate_book(chosen, '푸른꿈사업 지원금은 100만원입니다.', sources)

    def test_json_cannot_promote_review_or_forge_selection(self):
        book, sources = self.book()
        for mutation in ('promote', 'select'):
            bad = copy.deepcopy(book)
            s = bad['sentences'][0]
            if mutation == 'promote':
                s['candidates'].append(s['review_candidates'].pop())
            else:
                bad['selections'][s['sentence_id']] = s['review_candidates'][0]['candidate_id']
            with self.assertRaises(ValueError):
                validate_book(bad, '푸른꿈사업 지원금은 100만원입니다.', sources)

    def test_old_v3_reproduction_and_candidate_id_are_stable(self):
        book, sources = self.book()
        old = build_candidates('푸른꿈사업 지원금은 100만원입니다.', sources, method='lexical_v3')
        self.assertEqual(old['sentences'][0]['candidates'][0]['candidate_id'], book['sentences'][0]['candidates'][0]['candidate_id'])
        self.assertNotIn('review_candidates', old['sentences'][0])
        validate_book(old, '푸른꿈사업 지원금은 100만원입니다.', sources)

    def test_fixed_dataset_numeric_pairs_and_separate_metrics(self):
        raw = DATASET.read_bytes()
        self.assertEqual(normalized_dataset_sha256(raw), SYNTHETIC_POLICY_LF_SHA256)
        with offline():
            old = evaluate_dataset(json.loads(raw), 'lexical_v3')
            new = evaluate_dataset(json.loads(raw), 'lexical_v4')
        self.assertEqual([r['numeric_pairs'] for r in old['cases']], [r['numeric_pairs'] for r in new['cases']])
        self.assertEqual(sum(new['overall']['numeric_confusion'].values()), 82)
        cases = {r['case_id']: r for r in new['cases']}
        self.assertFalse(cases['F005']['retrieved'])
        self.assertIn('F005-P1', [r['annotation_id'] for r in cases['F005']['review_retrieved']])
        self.assertIn('F029-P2', [r['annotation_id'] for r in cases['F029']['retrieved']])
        self.assertEqual(new['overall'], metrics(new['cases']))
        self.assertEqual(new['review_only_metrics'], metrics([dict(r, retrieved=r['review_retrieved']) for r in new['cases']]))
        self.assertGreater(new['review_only_metrics']['no_evidence_false_positive_rate']['value'], 0)
        saved = json.loads(Path('evaluation/results/v3d6/report.json').read_text(encoding='utf-8'))
        self.assertEqual(old['overall'], saved['overall'])
        self.assertEqual([r['retrieved'] for r in old['cases']], [r['retrieved'] for r in saved['cases']])


class TriageAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.code = app_source(self.root)
        self.app = prepared_app(self.code, manual_new_title='등록 원문', manual_new_publisher='제공 기관', manual_new_text='푸른꿈사업 신청 마감은 2027년 4월 30일입니다.', draft='푸른꿈사업 신청은 다음 달 말까지 가능합니다.')
        self.click('자료 등록')
        self.click('근거 후보 탐색')

    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def test_review_visible_with_reason_and_no_approval_or_selection(self):
        book = self.app.session_state['evidence_candidates']
        self.assertFalse(book['sentences'][0]['candidates'])
        self.assertTrue(book['sentences'][0]['review_candidates'])
        self.assertTrue(any(e.label.startswith('동일성 확인 필요') for e in self.app.expander))
        self.assertTrue(any('상대 날짜' in i.value for i in self.app.info))
        self.assertFalse(any(w.label == '근거 후보 선택 (사실 검증 아님)' for w in self.app.selectbox))
        self.assertEqual(book['selections'], {})
        self.assertFalse(self.app.session_state['approval'])
        self.assertIsNone(self.app.session_state['checked'])
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_comparison_retains_original_metadata_and_prioritizes_missing_claims(self):
        from manual_sources import make_source

        claim = '모집 인원은 50명입니다.'
        missing = '완전히 별개의 가상 명칭입니다.'
        self.app = prepared_app(self.code, draft=claim + '\n' + missing + '\n' + claim, draft_title='푸른꿈사업')
        source = make_source('푸른꿈사업', '가상 기관', url='https://example.invalid/source',
                             published_at='2026-11-20', text=claim)
        self.app.session_state['manual_sources'] = [source]
        self.click('근거 후보 탐색')
        markdown = [m.value for m in self.app.markdown]
        labels = [v for v in markdown if v in ('**2. 선택 가능한 근거 부족**', '**1. 근거 미선택**', '**3. 근거 미선택**')]
        self.assertEqual(labels, ['**2. 선택 가능한 근거 부족**', '**1. 근거 미선택**', '**3. 근거 미선택**'])
        self.assertTrue(any('**50명**' in v for v in markdown))
        self.assertTrue(any(c.value == '발행일: 2026-11-20' for c in self.app.caption))
        self.assertEqual(sum(e.label == '등록 원문 전체 보기' for e in self.app.expander), 1)

    def test_save_reload_preserves_review_without_promoting_it(self):
        before = copy.deepcopy(self.app.session_state['evidence_candidates'])
        self.click('새 작업 저장')
        self.app = AppTest.from_string(self.code).run()
        self.click('불러오기')
        self.assertEqual(self.app.session_state['evidence_candidates'], before)
        self.assertEqual(before['selections'], {})
        self.assertFalse(self.app.session_state['approval'])
        self.assertFalse(self.app.session_state['publication_ready'])
        self.assertEqual(self.app.session_state['evidence_verification_status'], 'insufficient')

    def test_personal_approval_and_mock_check_do_not_validate_review(self):
        self.click('원고 재검증')
        self.app.checkbox(key='approval').check().run()
        self.app.run()
        book = self.app.session_state['evidence_candidates']
        self.assertFalse(book['sentences'][0]['candidates'])
        self.assertEqual(book['selections'], {})
        self.assertEqual(self.app.session_state['evidence_verification_status'], 'insufficient')
        self.assertTrue(self.app.session_state['evidence_review_required'])
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_edit_history_and_invalidation_work_with_review_only(self):
        before = self.app.session_state['draft']
        self.app.text_area(key=next(w.key for w in self.app.text_area if w.label == '직접 수정할 문장')).set_value('사용자가 직접 확인할 일정입니다.')
        self.click('문장 수정 반영')
        self.assertIsNone(self.app.session_state['evidence_candidates'])
        self.assertFalse(self.app.session_state['approval'])
        self.assertEqual(self.app.session_state['draft_revision_history'][0]['before_draft'], before)
        self.assertEqual(self.app.session_state['draft_revision_history'][0]['selected_candidate_id'], '')
        self.click('새 작업 저장')
        self.click('불러오기')
        self.assertEqual(self.app.session_state['draft_revision_history'][0]['before_draft'], before)

    def test_clear_exclusion_reason_is_visible(self):
        self.app.text_area(key='draft').set_value('붉은꿈사업 신청 기간은 4월입니다.').run()
        self.click('근거 후보 탐색')
        self.assertTrue(any(e.label.startswith('명확한 불일치로 제외') for e in self.app.expander))
        self.assertTrue(any('다른 사업·제도명' in i.value for i in self.app.info))


if __name__ == '__main__':
    unittest.main()
