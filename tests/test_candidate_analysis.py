import copy
import json
from pathlib import Path
import tempfile
import unittest

from streamlit.testing.v1 import AppTest
from app_test_support import app_source, prepared_app
from candidate_analysis import assess_numbers, categories
from evidence_candidates import build_candidates, validate_book, select_candidate
from manual_sources import make_source
from storage import validate_work


class AnalysisTests(unittest.TestCase):
    def book(self, draft, excerpts):
        return build_candidates(draft, [make_source(str(i), '기관', text=text)
                                       for i, text in enumerate(excerpts)])

    def test_application_period_ranked_above_shared_generic_keywords(self):
        book = self.book('청년 지원금 신청 기간은 5월입니다.',
                         ['청년 지원금 신청 대상은 만 19세입니다.', '접수 기간은 6월입니다.',
                          '청년 지원금 지원 금액은 50만원입니다.'])
        first = book['sentences'][0]['candidates'][0]
        self.assertEqual(first['excerpt'], '접수 기간은 6월입니다.')
        self.assertEqual(first['numeric_review']['label'], '수치 불일치 의심')
        self.assertEqual(categories('지원금 신청 기간'), {'application_period'})

    def test_amount_ranked_above_period_and_target(self):
        book = self.book('청년 지원 금액은 100만원입니다.',
                         ['청년 지원 신청 기간은 5월입니다.', '청년 지원 신청 대상은 만 19세입니다.',
                          '지급액은 50만원입니다.'])
        self.assertEqual(book['sentences'][0]['candidates'][0]['excerpt'], '지급액은 50만원입니다.')

    def test_target_ranked_above_amount(self):
        book = self.book('청년 신청 대상은 만 19세입니다.',
                         ['청년 신청 지원금은 50만원입니다.', '신청 자격은 만 20세입니다.'])
        self.assertEqual(book['sentences'][0]['candidates'][0]['excerpt'], '신청 자격은 만 20세입니다.')

    def test_100_vs_50_won_warning(self):
        review = assess_numbers('지원 금액은 100만 원입니다.', '지원 금액은 50만 원입니다.')
        self.assertEqual(review['status'], 'suspected_mismatch')
        self.assertEqual(review['differences'][0], {'kind': 'amount', 'claim': ['1000000'], 'source': ['500000']})

    def test_currency_unit_normalization_never_verifies(self):
        review = assess_numbers('지원 금액은 1,000,000원입니다.', '지원 금액은 100만원입니다.')
        self.assertEqual(review['status'], 'needs_review')
        self.assertEqual(review['differences'], [])
        self.assertEqual(review['claim_values'], review['source_values'])

    def test_equal_or_different_numbers_under_different_conditions_need_review(self):
        for claim, source in [('최대 지원금은 100만원입니다.', '기본 지원금은 100만원입니다.'),
                              ('월 지원금은 월 100만원입니다.', '연 지원금은 연 50만원입니다.'),
                              ('1인당 지원금은 100만원입니다.', '가구 지원금은 50만원입니다.'),
                              ('신청 대상은 만 19세입니다.', '신청 대상은 20세입니다.')]:
            with self.subTest(claim=claim):
                self.assertEqual(assess_numbers(claim, source)['status'], 'needs_review')

    def test_conditional_or_different_policy_context_is_not_comparable(self):
        for claim, source in [('소득 조건에 따라 지원 금액은 100만원입니다.', '지원 금액은 50만원입니다.'),
                              ('A사업 지원금은 100만원입니다.', 'B사업 지원금은 50만원입니다.'),
                              ('지원 금액은 100만원이 아닙니다.', '지원 금액은 50만원입니다.')]:
            self.assertEqual(assess_numbers(claim, source)['status'], 'needs_review')

    def test_year_age_dates_duration_differences(self):
        for claim, source, kind in [
                ('2026년 신청 대상은 청년입니다.', '2025년 신청 대상은 청년입니다.', 'year'),
                ('신청 대상은 만 19~34세입니다.', '신청 대상은 만 19~39세입니다.', 'age'),
                ('신청 기간은 5월 1일부터 5월 31일입니다.', '신청 기간은 6월 1일부터 6월 30일입니다.', 'date'),
                ('지원 기간은 6개월입니다.', '지원 기간은 12개월입니다.', 'duration')]:
            with self.subTest(kind=kind):
                review = assess_numbers(claim, source)
                self.assertEqual(review['status'], 'suspected_mismatch')
                self.assertIn(kind, [d['kind'] for d in review['differences']])

    def test_ambiguous_context_missing_values_or_range_granularity(self):
        for claim, source in [('지원 금액은 확인하세요.', '지원 금액은 50만원입니다.'),
                              ('신청 기간은 5월입니다.', '신청 기간은 5월 1일입니다.'),
                              ('신청 대상은 만 19~34세입니다.', '신청 대상은 만 19세입니다.'),
                              ('지원 금액은 100만원입니다.', '신청 기간은 5월입니다.'),
                              ('지원 금액은 100만원입니다.', '지원 금액은 50만원 또는 100만원입니다.'),
                              ('수치는 100입니다.', '수치는 50입니다.')]:
            with self.subTest(claim=claim, source=source):
                self.assertEqual(assess_numbers(claim, source)['label'], '추가 확인 필요')

    def test_mixed_fields_do_not_claim_comparability(self):
        review = assess_numbers('지원금은 100만원이며 신청 기간은 5월입니다.',
                                '지원금은 50만원이며 신청 기간은 6월입니다.')
        self.assertEqual(review['status'], 'needs_review')

    def test_v1_retained_and_common_identity_is_unchanged(self):
        sources = [make_source('자료', '기관', text='지원 금액은 50만원입니다.')]
        draft = '지원 금액은 100만원입니다.'
        old = build_candidates(draft, sources, method='lexical_v1')
        new = build_candidates(draft, sources)
        self.assertEqual(old['method'], 'lexical_v1')
        self.assertEqual(new['method'], 'lexical_v3')
        a, b = old['sentences'][0]['candidates'][0], new['sentences'][0]['candidates'][0]
        self.assertEqual(a['candidate_id'], b['candidate_id'])
        # Independently reconstruct the historical ID payload, without v2 metadata.
        from manual_sources import text_hash
        payload = {k: v for k, v in a.items() if k != 'candidate_id'}
        self.assertEqual(a['candidate_id'], text_hash(json.dumps(payload, ensure_ascii=False, sort_keys=True)))
        validate_book(old, draft, sources)
        selected = select_candidate(old, old['sentences'][0]['sentence_id'], a['candidate_id'])
        validate_book(selected, draft, sources)
        self.assertNotIn('numeric_review', a)

    def test_reordered_candidates_do_not_rebind_by_index(self):
        sources = [make_source('금액', '기관', text='청년 신청 지원 금액은 50만원입니다.'),
                   make_source('기간', '기관', text='접수 기간은 6월입니다.')]
        for i, row in enumerate(sources):
            row['source_id'] = str(i)
        draft = '청년 신청 기간은 5월입니다.'
        old = build_candidates(draft, sources, method='lexical_v1')
        new = build_candidates(draft, sources)
        self.assertNotEqual(old['sentences'][0]['candidates'][0]['source_id'],
                            new['sentences'][0]['candidates'][0]['source_id'])
        old = select_candidate(old, old['sentences'][0]['sentence_id'], old['sentences'][0]['candidates'][0]['candidate_id'])
        validate_book(old, draft, sources)
        self.assertEqual(new['selections'], {})

    def test_new_warning_and_rank_tampering_rejected(self):
        sources = [make_source('자료', '기관', text='지원 금액은 50만원입니다.')]
        draft = '지원 금액은 100만원입니다.'
        for field in ('numeric_review', 'relevance'):
            book = build_candidates(draft, sources)
            book['sentences'][0]['candidates'][0][field] = {}
            with self.assertRaises(ValueError):
                validate_book(book, draft, sources)
        book = build_candidates(draft, sources)
        book['method'] = 'unknown'
        with self.assertRaises(ValueError):
            validate_book(book, draft, sources)


class AnalysisAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.code = app_source(self.root)
        self.app = prepared_app(self.code, manual_new_title='푸른꿈사업', manual_new_publisher='제공 기관', manual_new_text='지원 금액은 50만원입니다.', draft_title='푸른꿈사업', draft='지원 금액은 100만원입니다.')
        self.click('자료 등록')

    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def choose(self):
        candidate = self.app.session_state['evidence_candidates']['sentences'][0]['candidates'][0]
        next(w for w in self.app.selectbox if w.label == '근거 후보 선택 (사실 검증 아님)').select(candidate['candidate_id']).run()

    def test_warning_selection_save_reload_and_safety(self):
        self.click('근거 후보 탐색')
        self.assertTrue(any(w.value.startswith('수치 불일치 의심') for w in self.app.warning))
        self.choose()
        self.click('원고 재검증')
        self.app.checkbox(key='approval').check().run()
        self.click('새 작업 저장')
        before = copy.deepcopy(self.app.session_state['evidence_candidates'])
        self.app = AppTest.from_string(self.code).run()
        self.click('불러오기')
        self.assertEqual(self.app.session_state['evidence_candidates'], before)
        self.assertTrue(self.app.session_state['approval'])
        self.assertFalse(self.app.session_state['publication_ready'])
        self.assertTrue(any(w.value.startswith('수치 불일치 의심') for w in self.app.warning))
        next(w for w in self.app.selectbox if w.label == '근거 후보 선택 (사실 검증 아님)').select('').run()
        self.assertFalse(self.app.session_state['approval'])

    def test_v1_load_keeps_approval_and_selection_until_explicit_research(self):
        old = build_candidates(self.app.session_state['draft'], self.app.session_state['manual_sources'], self.app.session_state['draft_title'], method='lexical_v1')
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
        self.assertTrue(any('이전 탐색 방식' in i.value for i in self.app.info))
        self.click('근거 후보 탐색')
        book = self.app.session_state['evidence_candidates']
        self.assertEqual(book['method'], 'lexical_v8')
        self.assertEqual(book['selections'], {})
        self.assertFalse(self.app.session_state['approval'])
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_equal_numbers_no_candidate_and_no_comparison_stay_safe(self):
        for draft in ('지원 금액은 50만원입니다.', '지원 금액은 확인하세요.', '해양 생태계 연구'):
            self.app.text_area(key='draft').set_value(draft).run()
            self.click('근거 후보 탐색')
            self.assertTrue(any('추가 확인 필요' in i.value for i in self.app.info))
            self.assertFalse(any(w.value.startswith('수치 불일치 의심') for w in self.app.warning))
            self.assertFalse(self.app.session_state['publication_ready'])


if __name__ == '__main__':
    unittest.main()
