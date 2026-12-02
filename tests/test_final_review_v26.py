"""Final review comparisons with supported variations and unsafe near-matches."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from evidence_candidates import CURRENT_METHOD, build_candidates, validate_book
from final_review import STATE, apply_stage, card_epoch, STAGES
from final_review_display import compare_claim
from manual_sources import make_source
import test_review_scope_v22 as fixtures


VARIANT_SOURCE = (
    '지원금: 한 사람당 300,000원',
    '모집 인원: 50명',
    '신청 기간: 2026년 11월 23일 ~ 12월 4일',
    '지원 대상: 가상시에 거주하는 만 19세부터 만 34세까지의 미취업 청년',
    '동일 연도 같은 사업 지원을 받은 사람은 신청 대상에서 제외됩니다.',
)


class ClaimComparisonTests(unittest.TestCase):
    def test_whole_supported_forms_compare_equal(self):
        for claim, source in zip(fixtures.CLAIMS, VARIANT_SOURCE):
            with self.subTest(claim=claim):
                self.assertEqual(compare_claim(claim, source), ('same_form', ()))

    def test_comparable_differences_resolve_to_actual_fields(self):
        for index, from_value, to_value, field in (
            (0, '30만', '35만', '지원금'),
            (0, '1인당', '총액', '지급 기준'),
            (2, '23일', '24일', '시작일'),
            (2, '4일', '5일', '종료일'),
            (3, '미취업 청년', '재직 근로자', '자격 요건'),
        ):
            with self.subTest(field=field):
                claim = fixtures.CLAIMS[index]
                status, differences = compare_claim(claim, claim.replace(from_value, to_value))
                self.assertEqual(status, 'different_values')
                self.assertEqual(differences[0][0], field)
                self.assertNotEqual(*differences[0][1:])

    def test_unknown_scope_must_not_be_normalized_away(self):
        for left, right in (
            (fixtures.CLAIMS[0], '지원금: 한 사람당 30만 원, 별도 심사 후 지급'),
            (fixtures.CLAIMS[0], '지원금: 30만 원'),
            (fixtures.CLAIMS[2], '신청 기간: 2026년 11월 23일 ~ 12월 4일 17시'),
            (fixtures.CLAIMS[3], fixtures.CLAIMS[3].replace('만 19~34세', '19~34세')),
            (fixtures.CLAIMS[4], '동일 연도 같은 사업 수혜자도 신청 대상에서 제외되지 않습니다.'),
            (fixtures.CLAIMS[4], VARIANT_SOURCE[4] + ' 단, 예외 적용 가능'),
            (fixtures.CLAIMS[4], VARIANT_SOURCE[4].replace('동일 연도', '직전 연도')),
        ):
            with self.subTest(right=right):
                self.assertEqual(compare_claim(left, right), ('needs_context', ()))


class CandidateCompatibilityTests(unittest.TestCase):
    def test_reference_improvement_does_not_rewrite_previous_book(self):
        text = '\n'.join(VARIANT_SOURCE)
        source = make_source(fixtures.TITLE, '가상 기관', text=text)
        old = build_candidates(fixtures.DRAFT, [source], fixtures.TITLE, method='lexical_v6')
        self.assertFalse(any(c['excerpt'] == VARIANT_SOURCE[4] for c in old['sentences'][4]['candidates']))
        self.assertTrue(any(c['excerpt'] == VARIANT_SOURCE[4] for c in old['sentences'][4]['review_candidates']))
        self.assertIs(validate_book(old, fixtures.DRAFT, [source], fixtures.TITLE), old)
        current = build_candidates(fixtures.DRAFT, [source], fixtures.TITLE, method=CURRENT_METHOD)
        self.assertTrue(any(c['excerpt'] == VARIANT_SOURCE[4] for c in current['sentences'][4]['candidates']))
        self.assertEqual(current['selections'], {})

    def test_written_identity_context_still_blocks_wrong_or_unproven_same_project(self):
        as_text = '\n'.join(VARIANT_SOURCE)
        for title, text, draft in (
            ('2025 ' + fixtures.TITLE, as_text, fixtures.DRAFT),
            (fixtures.TITLE, as_text.replace('2026년', '2025년'), fixtures.DRAFT),
            (fixtures.TITLE, as_text.replace('2026년 ', ''), fixtures.DRAFT.replace('2026년 ', '')),
            ('가상 청년 장학지원사업', as_text, fixtures.DRAFT),
            ('가상 중장년 학습비 지원사업', as_text, fixtures.DRAFT),
            (fixtures.TITLE, as_text.replace('가상시', '별빛시'), fixtures.DRAFT),
            (fixtures.TITLE, as_text.replace('미취업 청년', '재직 청년'), fixtures.DRAFT),
            (fixtures.TITLE, '주관: 별빛시\n' + as_text, '주관: 가상시\n' + fixtures.DRAFT),
            (fixtures.TITLE, '주관: 별빛시\n' + as_text, fixtures.DRAFT),
            (fixtures.TITLE, as_text + '\n은하장학사업 안내입니다.', fixtures.DRAFT),
            (fixtures.TITLE, as_text + '\n다만 별도로 정한 예외는 적용합니다.', fixtures.DRAFT),
        ):
            with self.subTest(title=title, text=text):
                source = make_source(title, '가상 기관', text=text)
                book = build_candidates(draft, [source], fixtures.TITLE, method=CURRENT_METHOD)
                sentence = next(row for row in book['sentences'] if row['text'] == fixtures.CLAIMS[4])
                self.assertFalse(any(c['excerpt'] == VARIANT_SOURCE[4] for c in sentence['candidates']))


class FinalReviewUITests(unittest.TestCase):
    def test_choose_five_variants_and_explicitly_finish_with_single_source_hold(self):
        with TemporaryDirectory() as root:
            app = AppTest.from_string(app_source(Path(root), routed=True))
            sources = [make_source(fixtures.TITLE, '가상 기관', text='\n'.join(VARIANT_SOURCE))]
            app.session_state['manual_sources'] = sources
            app.session_state['draft_title'] = fixtures.TITLE
            app.session_state['draft'] = fixtures.DRAFT
            app.run()
            app.sidebar.radio(key='workspace_page').set_value('facts').run()
            next(b for b in app.button if b.label == '근거 후보 탐색').click().run()
            for claim, excerpt in zip(fixtures.CLAIMS, VARIANT_SOURCE):
                row = next(r for r in app.session_state['evidence_candidates']['sentences'] if r['text'] == claim)
                candidate = next(c for c in row['candidates'] if c['excerpt'] == excerpt)
                widget = next(w for w in app.selectbox if w.key and w.key.endswith(row['sentence_id']))
                widget.select(candidate['candidate_id']).run()
            self.assertEqual(len(app.session_state['evidence_candidates']['selections']), 5)
            app.sidebar.radio(key='workspace_page').set_value('final').run()
            self.assertFalse(app.exception)
            self.assertFalse(app.session_state[STATE].reviews)
            self.assertFalse(any('대조 근거' in w.label for w in app.text_area))
            for label in ('출처 및 자료 확인 완료', '상충 정보 미평가 사유 확인',
                          '핵심 사실 대조 확인 완료', '개인정보와 최종 원고 확인 완료'):
                button = next(b for b in app.button if b.label == label)
                self.assertFalse(button.disabled, label)
                button.click().run()
            self.assertTrue(any(c.value.startswith('검수 단계 3/3') for c in app.caption))
            self.assertIn('최종 검수 상태: 보류', [row.value for row in app.markdown])
            self.assertNotIn('conflicts', app.session_state[STATE].reviews)
            self.assertFalse(app.session_state.get('approval', False))
            self.assertFalse(app.session_state['publication_ready'])

    def test_variant_does_not_hide_changed_payment_basis_or_enable_stage(self):
        source = '\n'.join(('지원금: 총액 300,000원', *VARIANT_SOURCE[1:]))
        with TemporaryDirectory() as root:
            app = fixtures.QuickReviewV22Tests.app(self, Path(root), source_text=source)
            self.assertTrue(next(b for b in app.button if b.label == '핵심 사실 대조 확인 완료').disabled)
            self.assertFalse(next(b for b in app.button if b.label == '개인정보와 최종 원고 확인 완료').disabled)
            self.assertTrue(any('지급 기준 (원고 1인당, 원문 총액)' in w.value for w in app.warning))
            text = [w.value for w in app.text]
            self.assertIn('원고 · ' + fixtures.CLAIMS[0], text)
            self.assertIn('등록 원문 · ' + fixtures.TITLE + '\n지원금: 총액 300,000원', text)
            self.assertFalse(any('날짜·기간 · 비교값 불일치' in w.value for w in app.warning))
            session = app.session_state[STATE]
            tokens = tuple(card_epoch(session, item) for item in STAGES['facts'][1])
            state = fixtures.QuickReviewV22Tests.snapshot(self, app)
            self.assertFalse(apply_stage(state, 'facts', session.epoch, tokens))
