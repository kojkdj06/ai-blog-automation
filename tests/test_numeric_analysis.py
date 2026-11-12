import copy
import json
from pathlib import Path
import tempfile
import unittest

from dataset_test_support import SYNTHETIC_POLICY_LF_SHA256, normalized_dataset_sha256

from app_test_support import app_source, prepared_app
from candidate_analysis import assess_numbers, assess_numbers_legacy
from evidence_candidates import build_candidates, select_candidate, validate_book
from manual_sources import make_source
from numeric_analysis import amount_value, numeric_values
from evaluate_offline import DATASET, evaluate_dataset, offline


class NumericTests(unittest.TestCase):
    def mismatch(self, left, right, kind):
        review = assess_numbers(left, right)
        self.assertEqual(review['status'], 'suspected_mismatch')
        self.assertIn(kind, [d['kind'] for d in review['differences']])
        return review

    def test_compound_amount_values(self):
        for expression, expected in [('1억 5천만', '150000000'), ('1억 2천만', '120000000'),
                                     ('1억 5000만', '150000000'), ('15000만', '150000000'),
                                     ('1.5억', '150000000'), ('150,000,000', '150000000'),
                                     ('1억 5천만 300', '150000300')]:
            with self.subTest(expression=expression):
                self.assertEqual(amount_value(expression), expected)

    def test_invalid_amount_units_not_partially_parsed(self):
        for expression in ('1,00', '5만 1억', '1억 2억', '1억 문자 5천만'):
            with self.subTest(expression=expression):
                self.assertIsNone(amount_value(expression))
        self.assertEqual(assess_numbers('지원 금액은 1,00원입니다.', '지원 금액은 200원입니다.')['status'], 'needs_review')

    def test_compound_amount_difference(self):
        review = self.mismatch('지원 금액은 1억 5천만 원입니다.', '지원 금액은 1억 2천만 원입니다.', 'amount')
        self.assertEqual(review['differences'][0]['claim'], ['150000000'])
        self.assertEqual(review['differences'][0]['source'], ['120000000'])

    def test_equal_compound_normalization_does_not_verify(self):
        for text in ('1.5억원', '15,000만원', '150,000,000원'):
            result = assess_numbers('지원 금액은 1억 5천만원입니다.', '지원 금액은 ' + text + '입니다.')
            self.assertEqual(result['status'], 'needs_review')
            self.assertEqual(result['claim_values']['amount'], result['source_values']['amount'])
            self.assertEqual(result['differences'], [])

    def test_percent_difference(self):
        self.mismatch('소득 기준은 중위소득 80% 이하입니다.', '소득 기준은 중위소득 100% 이하입니다.', 'percent')

    def test_percent_synonym_and_decimal_normalization(self):
        a = numeric_values('소득 기준은 80.0퍼센트 이하입니다.')
        b = numeric_values('소득 기준은 80% 이하입니다.')
        self.assertEqual(a['percent'], b['percent'])
        self.assertEqual(assess_numbers('소득 기준은 80.0퍼센트 이하입니다.', '소득 기준은 80% 이하입니다.')['status'], 'needs_review')

    def test_different_percent_basis_and_limits_defer(self):
        for left, right in [('중위소득 기준은 80% 이하입니다.', '평균소득 기준은 100% 이하입니다.'),
                            ('소득 기준은 80% 이상입니다.', '소득 기준은 100% 이하입니다.'),
                            ('개인 소득 기준은 80%입니다.', '가구 소득 기준은 100%입니다.')]:
            self.assertEqual(assess_numbers(left, right)['status'], 'needs_review')

    def test_people_difference_and_scope(self):
        self.mismatch('선정 인원은 100명입니다.', '선정 인원은 50명입니다.', 'people')
        self.mismatch('신청 인원은 100명입니다.', '신청 인원은 80명입니다.', 'people')

    def test_people_unit_normalization(self):
        self.assertEqual(numeric_values('선발 인원은 1천명입니다.')['people'], ['1000'])
        self.assertEqual(numeric_values('선발 인원은 0.1만 명입니다.')['people'], ['1000'])
        result = assess_numbers('선발 인원은 1천명입니다.', '선발 인원은 1,000명입니다.')
        self.assertEqual(result['status'], 'needs_review')
        self.assertEqual(result['differences'], [])

    def test_people_households_applicants_selected_and_region_do_not_mix(self):
        for left, right in [('선정 인원은 100명입니다.', '선정 인원은 50가구입니다.'),
                            ('신청 인원은 100명입니다.', '선정 인원은 50명입니다.'),
                            ('총 선발 인원은 300명입니다.', '권역별 선발 인원은 100명입니다.')]:
            self.assertEqual(assess_numbers(left, right)['status'], 'needs_review')

    def test_ambiguous_and_multiple_values_remain_review(self):
        for left, right in [('선정 인원은 0.15명입니다.', '선정 인원은 1명입니다.'),
                            ('선정 인원은 50~100명입니다.', '선정 인원은 50명입니다.'),
                            ('소득 기준은 80~100%입니다.', '소득 기준은 100%입니다.'),
                            ('지원 금액은 50~100만원입니다.', '지원 금액은 50만원입니다.'),
                            ('선정 인원은 100입니다.', '선정 인원은 50명입니다.'),
                            ('지원 금액은 50만원 또는 100만원입니다.', '지원 금액은 80만원입니다.')]:
            self.assertEqual(assess_numbers(left, right)['status'], 'needs_review')
        self.assertEqual(assess_numbers('2026년 지원 금액은 50만원, 100만원입니다.',
                                        '2027년 지원 금액은 80만원, 90만원입니다.')['status'], 'needs_review')
        for left, right in [('지원 금액은 1e6원입니다.', '지원 금액은 50원입니다.'),
                            ('소득 기준은 1,00%입니다.', '소득 기준은 50%입니다.')]:
            self.assertEqual(assess_numbers(left, right)['status'], 'needs_review')

    def test_income_and_assets_money_are_comparable_but_not_other_items(self):
        self.mismatch('월 소득 기준은 200만원 이하입니다.', '월 소득 기준은 250만원 이하입니다.', 'amount')
        self.mismatch('재산 기준은 2억원 이하입니다.', '재산 기준은 3억원 이하입니다.', 'amount')
        self.assertEqual(assess_numbers('금융 재산은 5000만원입니다.', '총재산은 5000만원입니다.')['status'], 'needs_review')
        self.assertEqual(assess_numbers('월 소득 기준은 200만원입니다.', '지원 금액은 250만원입니다.')['status'], 'needs_review')

    def test_different_business_and_conditional_values_are_not_compared(self):
        for left, right in [('푸른꿈사업 지원금은 100만원입니다.', '붉은꿈사업 지원금은 50만원입니다.'),
                            ('별빛마을 가상지원 지원 금액은 100만원입니다.', '달숲 가상지원 지원 금액은 50만원입니다.'),
                            ('소득 조건에 따라 지원 금액은 100만원입니다.', '지원 금액은 50만원입니다.'),
                            ('최대 지원 금액은 100만원입니다.', '기본 지원 금액은 50만원입니다.')]:
            self.assertEqual(assess_numbers(left, right)['status'], 'needs_review')

    def test_existing_age_range_not_mistaken_for_money_range(self):
        self.mismatch('은하뜰 가상지원 연령은 만 18~29세입니다.', '은하뜰 가상지원 연령은 만 19~29세입니다.', 'age')

    def test_old_candidate_numeric_snapshot_and_id_remain_valid(self):
        sources = [make_source('등록 자료', '기관', text='푸른꿈사업 지원 금액은 1억 2천만원입니다.')]
        claim = '푸른꿈사업 지원 금액은 1억 5천만원입니다.'
        old = build_candidates(claim, sources, method='lexical_v4')
        new = build_candidates(claim, sources, method='lexical_v5')
        a, b = old['sentences'][0]['candidates'][0], new['sentences'][0]['candidates'][0]
        self.assertEqual(a['candidate_id'], b['candidate_id'])
        self.assertEqual(a['numeric_review'], assess_numbers_legacy(claim, sources[0]['text']))
        self.assertEqual(b['numeric_review']['status'], 'suspected_mismatch')
        for book in (old, new):
            validate_book(select_candidate(book, book['sentences'][0]['sentence_id'], a['candidate_id']), claim, sources)

    def test_fixed_dataset_and_no_new_pair_errors(self):
        raw = DATASET.read_bytes()
        self.assertEqual(normalized_dataset_sha256(raw), SYNTHETIC_POLICY_LF_SHA256)
        with offline():
            before = evaluate_dataset(json.loads(raw), 'lexical_v4')
            after = evaluate_dataset(json.loads(raw), 'lexical_v5')
        saved = json.loads(Path('evaluation/results/v3d7/report.json').read_text(encoding='utf-8'))
        self.assertEqual(before['overall'], saved['overall'])
        self.assertEqual([r['numeric_pairs'] for r in before['cases']], [r['numeric_pairs'] for r in saved['cases']])
        self.assertEqual(sum(after['overall']['numeric_confusion'].values()), 82)
        for old, new in zip(before['cases'], after['cases']):
            self.assertEqual([r['algorithm_candidate_id'] for r in old['retrieved']], [r['algorithm_candidate_id'] for r in new['retrieved']])
            for a, b in zip(old['numeric_pairs'], new['numeric_pairs']):
                if a['predicted'] == a['expected']:
                    self.assertEqual(b['predicted'], b['expected'])
            if new['case_id'] in ('F011', 'F019', 'F025'):
                self.assertEqual(new['numeric_pairs'][0]['predicted'], 'suspected_mismatch')


class NumericAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.code = app_source(self.root)
        self.app = prepared_app(self.code, manual_new_title='푸른꿈사업', manual_new_publisher='제공 기관',
                                manual_new_text='소득 기준은 중위소득 100% 이하입니다.', draft_title='푸른꿈사업',
                                draft='소득 기준은 중위소득 80% 이하입니다.')
        self.click('자료 등록')
        self.click('근거 후보 탐색')

    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def test_percent_warning_render_roundtrip_and_edit_protection(self):
        self.assertTrue(any('백분율(%)' in w.value and '80' in w.value and '100' in w.value for w in self.app.warning))
        book = copy.deepcopy(self.app.session_state['evidence_candidates'])
        self.assertEqual(book['method'], 'lexical_v5')
        cid = book['sentences'][0]['candidates'][0]['candidate_id']
        next(w for w in self.app.selectbox if w.label == '근거 후보 선택 (사실 검증 아님)').select(cid).run()
        self.click('원고 재검증')
        self.app.checkbox(key='approval').check().run()
        self.click('새 작업 저장')
        self.click('불러오기')
        self.assertTrue(self.app.session_state['approval'])
        self.assertFalse(self.app.session_state['publication_ready'])
        next(w for w in self.app.text_area if w.label == '직접 수정할 문장').set_value('사용자가 소득 기준을 추가 확인합니다.')
        self.click('문장 수정 반영')
        self.assertFalse(self.app.session_state['approval'])
        self.assertIsNone(self.app.session_state['evidence_candidates'])
        self.assertEqual(self.app.session_state['draft_revision_history'][0]['selected_candidate_id'], cid)
        self.click('기존 작업 변경사항 저장')
        self.click('불러오기')
        self.assertEqual(len(self.app.session_state['draft_revision_history']), 1)

    def test_people_warning_display_with_unverified_publication(self):
        self.app.text_area(key='draft').set_value('선정 인원은 100명입니다.').run()
        row = self.app.session_state['manual_sources'][0]
        from manual_sources import revision
        prefix = 'manual_edit_' + row['source_id'] + '_' + revision([row]) + '_'
        self.app.text_area(key=prefix + 'text').set_value('선정 인원은 50명입니다.')
        self.click('자료 수정 반영')
        self.click('근거 후보 탐색')
        self.assertTrue(any('인원(명)' in w.value and '100' in w.value and '50' in w.value for w in self.app.warning))
        self.assertEqual(self.app.session_state['evidence_verification_status'], 'insufficient')
        self.assertFalse(self.app.session_state['publication_ready'])


if __name__ == '__main__':
    unittest.main()
