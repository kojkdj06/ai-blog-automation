"""간편 검수 화면 배치(원문 → 원고)·자료 간 상충 원문 표시·게시용 요약의 앞 문장 의존 문장 뒤로 미루기."""
import unittest
from unittest.mock import MagicMock, patch

import publication as pub
import simple_review as sr
from final_review import ComparisonFinding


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
        self.assertEqual(texts[0], '**등록 원문 발췌 (근거)**')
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


class ConflictFindingTests(unittest.TestCase):
    def test_groups_by_message_with_pairs_once(self):
        a = ComparisonFinding('명칭 차이', '원고 A', '원문 A', '서울시')
        issues = {'conflicts': [a, a, ComparisonFinding('명칭 차이', '원고 B', '원문 B', '행안부'),
                                ComparisonFinding('AI 비교에서 자료 간 잠재 충돌이 보고됐습니다.')]}
        grouped = sr.conflict_findings(issues)
        self.assertEqual([m for m, _ in grouped], ['명칭 차이', 'AI 비교에서 자료 간 잠재 충돌이 보고됐습니다.'])
        self.assertEqual(grouped[0][1], [('원고 A', '원문 A', '서울시'), ('원고 B', '원문 B', '행안부')])
        self.assertEqual(grouped[1][1], [])

    def test_empty(self):
        self.assertEqual(sr.conflict_findings({'conflicts': []}), [])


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
