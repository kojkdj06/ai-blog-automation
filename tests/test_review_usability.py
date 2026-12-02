"""Offline tests for item-specific display and reusable source excerpts."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from claim_review import review_claims
from content_quality import STATE as QUALITY_STATE
from evidence_candidates import build_candidates, select_candidate
from final_review import STATE as REVIEW_STATE
from manual_sources import make_source
from review_comparison import card_evidence, selected_pairs


SOURCE_TITLE = '푸른이음사업'
GENERIC_TITLE = '가상 청년 안내'
CLAIMS = (
    '지원 금액은 1인당 30만 원입니다.',
    '모집 인원은 50명입니다.',
    '신청 기간은 2026년 11월 23일부터 12월 4일까지입니다.',
    '지원 대상은 가상시 거주 만 19~34세 미취업 청년입니다.',
    '푸른이음사업 수혜자는 같은 해 신청 대상에서 제외됩니다.',
)
SOURCE_TEXT = '\n'.join(CLAIMS)
DRAFT = SOURCE_TEXT + ('\n아래 내용을 차례대로 살펴봅니다.\n참여를 생각하는 독자를 위한 안내입니다.'
                       '\n일정을 미리 챙겨 두세요.\n자세한 사항은 공고를 확인하세요.'
                       '\n이 글은 신청 전 참고용입니다.\n읽어 주셔서 감사합니다.')


def sample(title):
    sources = [make_source(SOURCE_TITLE, '가상시', text=SOURCE_TEXT, published_at='2026-11-20')]
    book = build_candidates(DRAFT, sources, title, method='lexical_v5')
    for row in book['sentences']:
        exact = next((c for c in row['candidates'] if c['match_kind'] == 'substring'), None)
        if exact:
            book = select_candidate(book, row['sentence_id'], exact['candidate_id'])
    return dict(draft=DRAFT, draft_title=title, manual_sources=sources, evidence_candidates=book)


class ReviewUsabilityTests(unittest.TestCase):
    def test_category_display_never_substitutes_unrelated_pairs(self):
        state = sample(GENERIC_TITLE)
        pairs, count = selected_pairs(state)
        self.assertEqual((len(pairs), count), (1, 11))
        grouped = card_evidence(pairs, None, None, state['manual_sources'])
        self.assertEqual([row['text'] for row, _ in grouped['scope']], [CLAIMS[4]])
        for item in ('numbers', 'dates', 'conflicts'):
            self.assertEqual(grouped[item], [])
        first = state['evidence_candidates']['sentences'][0]
        self.assertFalse(first['candidates'])
        self.assertTrue(first['review_candidates'])

        state = sample(SOURCE_TITLE)
        grouped = card_evidence(selected_pairs(state)[0], None, None, state['manual_sources'])
        for item, expected in [('numbers', CLAIMS[:2]), ('dates', CLAIMS[2:3]), ('scope', CLAIMS[3:])]:
            self.assertEqual(tuple(row['text'] for row, _ in grouped[item]), expected)

    def test_conflicts_come_from_valid_source_pairs_and_are_not_selected(self):
        draft = '신청 인원은 50명입니다.'
        sources = [make_source(SOURCE_TITLE, f'가상 자료 {amount}', text=f'신청 인원은 {amount}명입니다.')
                   for amount in (50, 60)]
        local = review_claims(draft, sources, SOURCE_TITLE)
        self.assertTrue(local['sentences'][0]['source_conflicts'])
        result = card_evidence([], local, None, sources)
        (sentence, left, right), = result['conflicts']
        self.assertEqual(sentence['text'], draft)
        self.assertNotEqual(left['source_id'], right['source_id'])
        self.assertFalse(result['source'])
        self.assertFalse(card_evidence([], local, None, sources[:1])['conflicts'])

    def app(self, root, title, page):
        app = AppTest.from_string(app_source(root, routed=True))
        for key, value in sample(title).items():
            app.session_state[key] = value
        app.run()
        app.sidebar.radio(key='workspace_page').set_value(page).run()
        self.assertFalse(app.exception)
        return app

    def test_partial_scope_stays_blocked_and_allows_explicit_manual_record(self):
        with TemporaryDirectory() as root, patch('openai_review.post_response') as post:
            app = self.app(Path(root), GENERIC_TITLE, 'final')
            checks = {box.label: box.disabled for box in app.checkbox}
            self.assertEqual(sum(checks.values()), 5)
            form = next(b for b in app.button if b.label == '금액·수치 독립 검토 기록')
            form.click().run()
            self.assertNotIn('numbers', app.session_state[REVIEW_STATE].reviews)
            next(w for w in app.text_area if w.label == '금액·수치 대조 근거').set_value(
                '공고의 1인당 30만 원과 모집 50명을 대조함.')
            next(w for w in app.checkbox if w.label == '원고와 원문을 직접 대조했습니다.'
                 and '_numbers_' in w.key).check()
            next(b for b in app.button if b.label == '금액·수치 독립 검토 기록').click().run()
            self.assertEqual(app.session_state[REVIEW_STATE].reviews['numbers'].outcome, 'manual')
            self.assertIn('최종 검수 상태: 보류', [m.value for m in app.markdown])
            self.assertFalse(app.session_state['publication_ready'])
            app.sidebar.radio(key='workspace_page').set_value('draft').run()
            for body in (DRAFT.replace('30만', '40만'), DRAFT):
                next(w for w in app.text_area if w.label == '원고').set_value(body).run()
            self.assertNotIn('numbers', app.session_state[REVIEW_STATE].reviews)
            post.assert_not_called()

    def test_quality_prefills_only_current_selected_sentence_without_scoring(self):
        with TemporaryDirectory() as root:
            app = self.app(Path(root), SOURCE_TITLE, 'quality')
            next(b for b in app.button if b.label == '로컬 품질 점검 시작').click().run()
            def quote():
                return next(w for w in app.text_area if w.label == '대조한 원문 구절').value
            self.assertEqual(quote(), CLAIMS[0])
            next(w for w in app.selectbox if w.label == '문장 판정').select('confirmed')
            next(b for b in app.button if b.label == '문장 대조 기록').click().run()
            self.assertFalse(app.session_state[QUALITY_STATE].claims)
            next(w for w in app.selectbox if w.label == '문장 판정').select('confirmed')
            next(w for w in app.text_input if w.label == '문장 판정 근거').set_value('가상 공고 금액을 직접 대조함.')
            next(b for b in app.button if b.label == '문장 대조 기록').click().run()
            self.assertEqual(len(app.session_state[QUALITY_STATE].claims), 1)
            self.assertEqual(quote(), CLAIMS[1])
            self.assertTrue(any('평가한 항목 없음 · 점수 미산정' in m.value for m in app.markdown))
