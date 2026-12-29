"""간편 검수 화면 배치(원문 → 원고)·자료 간 상충 원문 표시·게시용 요약의 앞 문장 의존 문장 뒤로 미루기."""
import unittest
from unittest.mock import MagicMock, patch

from case_evidence import auto_link
from evidence_candidates import CURRENT_METHOD, build_candidates
from final_review import ComparisonFinding, comparison_coverage
from manual_sources import make_source
import publication as pub
from review_comparison import selected_pairs
import simple_review as sr


class SourceFirstPairTests(unittest.TestCase):
    def test_source_first_puts_excerpt_left_arrow_middle_claim_right(self):
        import review_comparison as rc
        calls = []
        columns = [MagicMock(), MagicMock(), MagicMock()]
        for index, column in enumerate(columns):
            column.__enter__ = lambda self, i=index: calls.append(('enter', i))
            column.__exit__ = lambda *args: None
        fake = MagicMock()
        fake.columns.return_value = columns
        fake.markdown.side_effect = lambda text: calls.append(('md', text))
        with patch.dict('sys.modules', {'streamlit': fake}):
            rc.render_pair('원고 문장', '원문 구절', labels=sr.PAIR_LABELS, source_first=True)
        texts = [c[1] for c in calls if c[0] == 'md']
        self.assertEqual(texts[0], '**원문 (근거)**')
        self.assertIn('원문 구절', texts[1])
        self.assertEqual(texts[2], '**→**')
        self.assertEqual(texts[3], '**원고 (확인할 문장)**')
        self.assertIn('원고 문장', texts[4])

    def test_default_order_unchanged_for_other_screens(self):
        import review_comparison as rc
        texts = []
        fake = MagicMock()
        fake.columns.return_value = [MagicMock(), MagicMock()]
        fake.markdown.side_effect = texts.append
        with patch.dict('sys.modules', {'streamlit': fake}):
            rc.render_pair('원고 문장', '원문 구절')
        self.assertEqual(texts[0], '**원고**')
        self.assertEqual(texts[2], '**등록 원문 발췌**')

    def test_percent_followed_by_a_letter_does_not_leave_asterisks_on_the_screen(self):
        """'**89%**가'는 굵게 바뀌지 않고 별표가 그대로 보인다(마크다운 규칙). 기호는 굵은 글씨 밖에 둔다."""
        from review_comparison import highlighted
        for text, shown in (('조사에서는 89%가 만족', '조사에서는 **89**%가 만족'), ('100％다', '**100**％다'),
                            ('직원 63% 이상의', '직원 **63**% **이상**의')):
            self.assertEqual(highlighted(text), shown)


class ConflictViewTests(unittest.TestCase):
    """'자료 간 상충' 칸: 다르게 말할 수 있는 곳은 늘 보이고, 같은 대상인지만 모르는 구절은 접는다."""

    def view(self, second, first='가상 청년 월세 사업은 청년에게 월 20만 원을 지원한다.'):
        sources = [make_source('가상 안내', '가상시', url='https://www.example.go.kr/a', published_at='2026-12-01', text=first),
                   make_source('가상 보도자료', '가상도', url='https://www.example.go.kr/b', published_at='2026-12-02', text=second)]
        draft = f'가상 청년 월세 사업은 청년에게 월 20만 원을 지원합니다 [자료 ID: {sources[0]["source_id"]}].'
        state = dict(draft=draft, draft_title='가상 청년 월세', manual_sources=sources, evidence_candidates=auto_link(
            build_candidates(draft, sources, '가상 청년 월세', method=CURRENT_METHOD)))
        pairs, count = selected_pairs(state)
        shown, _, _, issues, _ = comparison_coverage(state, pairs, count, None, None)
        return sr.conflict_view(state, shown, issues)[:4], issues

    def test_another_amount_in_another_source_is_always_shown_side_by_side(self):
        (pairs, _, _, unsure), issues = self.view('가상 청년 월세 사업은 청년에게 월 25만 원을 지원한다.')
        self.assertTrue(issues['conflicts'])
        self.assertEqual([[name for name, _ in pair] for pair in pairs], [['가상 안내', '가상 보도자료']])
        self.assertIn('25만', pairs[0][1][1])
        self.assertFalse(any('25만' in text for _, text in unsure))

    def test_the_same_amount_is_only_counted(self):
        (pairs, lines, notes, unsure), issues = self.view('가상 청년 월세 사업은 모든 청년에게 월 20만 원을 지원한다.')
        self.assertTrue(issues['conflicts'])
        self.assertEqual((pairs, lines, notes), ([], [], []))
        self.assertIn('가상 보도자료', [name for name, _ in unsure])

    def test_a_passage_that_only_says_less_is_folded(self):
        (pairs, lines, notes, unsure), _ = self.view('가상 청년 주거 사업은 월세 20만 원 상당을 돕는다.')
        self.assertEqual((pairs, lines, notes), ([], [], []))

    def test_an_opposite_limit_is_not_folded(self):
        self.assertTrue(sr._disagree('5명 이상 모집', '5명 이하 모집'))
        self.assertFalse(sr._disagree('5명 이상 모집', '5명 이상 뽑음'))

    def test_large_numbers_are_read_whole(self):
        self.assertFalse(sr._disagree('추경은 13조 8000억 원이다.', '총액 13조 8천억 원을 편성했다.'))
        self.assertTrue(sr._disagree('추경은 13조 8000억 원이다.', '추경은 12조 8000억 원이다.'))
        self.assertFalse(sr._disagree('4만 2000명을 뽑는다.', '모두 4만2천 명을 뽑는다.'))
        self.assertTrue(sr._disagree('4만 2000명을 뽑는다.', '모두 2000명을 뽑는다.'))
        self.assertTrue(sr._disagree('신청은 10월 1일부터다.', '신청은 10월 2일부터다.'))

    def test_only_the_same_topic_with_its_own_value_on_each_side_is_laid_out(self):
        claim = '가상 구직촉진수당은 월 60만 원이다.'
        self.assertTrue(sr._clearly_disagree(claim, '가상 구직촉진수당은 월 50만 원이다.'))
        self.assertFalse(sr._clearly_disagree(claim, '매입임대주택 한 채의 공급 단가는 2000만 원이다.'))
        self.assertFalse(sr._clearly_disagree(claim, '가상 구직촉진수당은 월 60만 원이며 가족수당은 10만 원이다.'))

    def test_a_difference_about_another_topic_stays_on_one_line_per_sentence(self):
        claim = '가상 구직촉진수당은 월 60만 원이다.'
        others = ['매입임대주택 한 채의 공급 단가는 2000만 원이다.', '교통비 지원 한도는 1년에 20만 원이다.', '기존 50만 원에서 60만 원으로 올린 수당이다.']
        reason = '모르는 이유'
        state = dict(draft='', manual_sources=[], evidence_candidates=dict(context_revision='', sentences=[dict(text=claim, review_candidates=[
            dict(excerpt=text, candidate_id=text, classification=dict(reason=reason)) for text in others], sentence_id='s')]))
        pairs, lines, notes, unsure = sr.conflict_view(
            state, {}, {'conflicts': [ComparisonFinding(reason, claim, text, '가상 자료') for text in others]})[:4]
        self.assertEqual((pairs, notes, unsure), ([], [], []))
        self.assertEqual(lines, [(('원고', claim), [('가상 자료', text) for text in others])])  # 하나도 숨기지 않는다
        self.assertEqual([sr._difference(claim, text) for text in others], [['2000만 원'], ['20만 원'], ['50만 원']])

    def test_a_denial_in_the_other_source_is_not_folded(self):
        (pairs, _, _, _), _ = self.view('가상 청년 월세 사업은 청년에게 월 20만 원을 지원하지 않는다.')
        self.assertTrue(any('않는다' in text for pair in pairs for _, text in pair))

    def test_a_doubt_the_ai_or_the_app_raised_is_never_folded(self):
        doubt = ComparisonFinding('AI 비교에서 자료 간 잠재 충돌이 보고됐습니다.')
        named = ComparisonFinding('모르는 새 문구', '원고', '구절', '가상 자료')
        pairs, lines, notes, unsure = sr.conflict_view({}, {}, {'conflicts': [doubt, named, named]})[:4]
        self.assertEqual(notes, [(doubt.message, []), (named.message, [('원고', '구절', '가상 자료')])])
        self.assertEqual((pairs, lines, unsure), ([], [], []))


class SummaryDanglingTests(unittest.TestCase):
    def test_dangling_detection(self):
        self.assertTrue(pub._dangling('이번 안내서에서는 생애주기를 4단계로 분류했습니다.'))
        self.assertTrue(pub._dangling('이를 통해 기업은 역량을 높입니다.'))
        self.assertTrue(pub._dangling('특히 책임성 기준은 2단계로 나뉩니다.'))
        self.assertFalse(pub._dangling('개인정보보호위원회는 처리 기준을 공개했습니다.'))
        self.assertFalse(pub._dangling('이용자는 신청할 수 있습니다.'))
        self.assertFalse(pub._dangling('그린카드 발급은 무료입니다.'))

    def test_section_prefers_standalone_sentence_over_dangling_one_with_number(self):
        lead = '개인정보보호위원회는 생성형 인공지능 서비스를 위한 개인정보 처리 기준을 마련하여 공개했습니다.'
        dangling = '이번 안내서에서는 생성형 AI 생애주기를 4단계로 분류하고 단계별 안전조치를 제시했습니다.'
        structure = [
            ('h', '행안부'), ('p', [('행정안전부는 2026년 10월 1일 공공부문 인공지능 윤리기준을 확정했습니다.', ['a'])]),
            ('h', '서울시'), ('p', [('서울시는 2026년 1월부터 인공지능 활용 윤리 지침을 적용한다고 밝혔습니다.', ['b'])]),
            ('h', '개인정보위'), ('p', [(lead, ['c']), (dangling, ['c'])]),
        ]
        lines = pub._summary_sentences(structure, {'a': 1, 'b': 2, 'c': 3})
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[2].startswith(lead))
        self.assertFalse(any(line.startswith('이번') for line in lines))

    def test_dangling_sentence_still_used_when_nothing_else(self):
        structure = [('p', [('이번 안내서에서는 생애주기를 4단계로 분류하고 안전조치를 제시했습니다.', ['c']),
                            ('행정안전부는 2026년 10월 1일 공공부문 인공지능 윤리기준을 확정했습니다.', ['a']),
                            ('서울시는 2026년 1월부터 인공지능 활용 윤리 지침을 적용한다고 밝혔습니다.', ['b'])])]
        lines = pub._summary_sentences(structure, {'a': 1, 'b': 2, 'c': 3})
        self.assertEqual(len(lines), 3)


if __name__ == '__main__':
    unittest.main()
