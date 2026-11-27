from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from final_review import STATE
from final_review_display import comparison_rows, personal_hints
import test_review_scope_v22 as fixtures


class ComparisonDisplayTests(unittest.TestCase):
    def test_tables_use_only_actual_values_and_preserve_basis(self):
        pair = ({'text': '지원금은 1인당 최대 30만 원이며 모집 인원은 50명입니다. 신청 마감은 12월 4일입니다.'},
                {'excerpt': '지원금은 1인당 300,000원이며 모집 인원은 60명입니다. 신청 마감은 12월 4일입니다.'})
        numbers = comparison_rows('numbers', [pair])
        self.assertEqual([row['항목'] for row in numbers], ['지원금', '모집 인원', '지급 기준 및 한도', '집계 기준'])
        self.assertEqual([row['비교 결과'] for row in numbers],
                         ['수치 일치', '차이 있음 · 직접 확인', '차이 있음 · 직접 확인', '표현 일치'])
        self.assertIn('최대', numbers[2]['원고'])
        self.assertNotIn('12월', str(numbers))
        self.assertNotIn('지원금', str(comparison_rows('dates', [pair])))

    def test_missing_date_endpoint_and_actual_target_phrases(self):
        date = ({'text': '신청 기간은 2026년 11월 23일부터 12월 4일까지입니다.'},
                {'excerpt': '신청은 2026년 11월 23일부터 가능합니다.'})
        by_label = {row['항목']: row for row in comparison_rows('dates', [date])}
        self.assertEqual(by_label['종료일']['원고'], '12월 4일')
        self.assertEqual(by_label['종료일']['원문'], '—')
        scope = fixtures.CLAIMS[3] + '\n' + fixtures.CLAIMS[4]
        pair = ({'text': scope + '\n지원금은 30만 원입니다.'}, {'excerpt': scope})
        rows = comparison_rows('scope', [pair])
        self.assertEqual({row['항목'] for row in rows}, {'거주 요건', '연령 요건', '자격 요건', '제외 조건'})
        self.assertNotIn('30만 원', str(rows))

    def test_personal_hints_contain_only_the_detected_token(self):
        self.assertEqual(personal_hints('가상 제목', '문의는 person@example.invalid로 해 주세요.'), ['person@example.invalid'])
        self.assertEqual(personal_hints('가상 제목', '첫 문장을 확인하세요.'), [])


class DisplayUITests(unittest.TestCase):
    app = fixtures.QuickReviewV22Tests.app

    def card(self, app, title):
        return next(block for block in app.main.children.values()
                    if getattr(block, 'type', None) == 'flex_container'
                    and any(w.value == f'### {title}' for w in block.markdown))

    def test_default_tables_and_details_are_separate(self):
        with TemporaryDirectory() as root:
            app = self.app(Path(root))
            facts = self.card(app, '2. 핵심 사실 검수')
            tables = [element.proto.body for element in facts.get('html')]
            for content, expected, forbidden in zip(
                    tables, ('30만 원', '12월 4일', '미취업 청년'), ('12월 4일', '30만 원', '30만 원')):
                self.assertIn(expected, content)
                self.assertNotIn(forbidden, content)
            self.assertGreaterEqual(len(tables), 3)
            for title in ('관련 원고 및 원문 발췌', '최종 검수용 등록 원문 전체 보기'):
                details = next(e for e in facts.expander if e.label == title)
                self.assertFalse(details.proto.expanded)
            self.assertEqual(sum(e.label == '최종 검수용 등록 원문 전체 보기' for e in app.expander), 1)
            source = self.card(app, '1. 출처 및 자료 검수')
            self.assertTrue(any('누락 정보' in w.value and '출처 링크' in w.value for w in source.warning))

    def test_single_source_ack_remains_unassessed_and_does_not_grant_approval(self):
        with TemporaryDirectory() as root:
            app = self.app(Path(root))
            next(b for b in app.button if b.label == '상충 정보 미평가 사유 확인').click().run()
            self.assertNotIn('conflicts', app.session_state[STATE].reviews)
            self.assertTrue(next(c for c in app.checkbox if c.label == '상충 정보 확인').disabled)
            self.assertTrue(any('상충 정보는 미평가' in c.value for c in app.caption))
            self.assertFalse(app.session_state['publication_ready'])

    def test_conflict_card_shows_both_sources_and_keeps_quick_check_blocked(self):
        with TemporaryDirectory() as root:
            app = self.app(Path(root), second_source=fixtures.SOURCE.replace('30만', '35만'))
            card = self.card(app, '2. 핵심 사실 검수')
            table = card.get('html')[0].proto.body
            self.assertIn('출처 간 상충 의심', table)
            self.assertIn('가상 기관', table)
            self.assertIn('가상 기관 2', table)
            self.assertTrue(next(c for c in card.checkbox if c.label == '상충 정보 확인').disabled)
            self.assertFalse(any(b.label == '상충 정보 미평가 사유 확인' for b in card.button))
            basis = next(w for w in card.text_area if w.label == '상충 정보 대조 근거').value
            self.assertIn('30만 원', basis)
            self.assertIn('35만 원', basis)

    def test_edited_basis_requires_explicit_confirmation(self):
        with TemporaryDirectory() as root:
            app = self.app(Path(root), source_text=fixtures.SOURCE.replace('30만', '35만'))
            card = self.card(app, '2. 핵심 사실 검수')
            basis = next(w for w in card.text_area if w.label == '금액·수치 대조 근거')
            self.assertIn('35만 원', basis.value)
            submit = next(b for b in card.button if b.label == '금액·수치 독립 검토 기록')
            submit.click().run()
            self.assertNotIn('numbers', app.session_state[STATE].reviews)
            card = self.card(app, '2. 핵심 사실 검수')
            next(w for w in card.text_area if w.label == '금액·수치 대조 근거').set_value('가상 공고 금액과 원고를 직접 대조했습니다.')
            next(w for w in card.checkbox if w.label == '원고와 원문을 직접 대조했습니다.' and '_numbers_' in w.key).check()
            next(b for b in card.button if b.label == '금액·수치 독립 검토 기록').click().run()
            self.assertEqual(app.session_state[STATE].reviews['numbers'].outcome, 'manual')
            self.assertFalse(app.session_state['publication_ready'])
