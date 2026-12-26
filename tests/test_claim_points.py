"""4단계 문장별 대조 도우미(claim_points): 원고 문장의 말이 원문 어디에 있는지, 함께 볼 구절. 외부 호출 없음."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from case_evidence import auto_link
import claim_points as cp
from evidence_candidates import CURRENT_METHOD, build_candidates
import final_review as fr
from manual_sources import make_source
import simple_review as sr

LEAD = '내년도 예산이 825조 원 규모로 확정되면서 국민 생활과 밀접한 민생 지원도 한층 확대된다.'
YOUTH = '청년미래적금 가입 대상을 늘리고, 청년 월세 지원은 월 20만 원씩 최대 24개월 지급한다.'
VOUCHER = '지역사랑상품권 발행에는 1조 1500억 원을 투입한다.'
CLAIM = '최근 2027년도 민생 예산이 확정되면서 청년층을 위한 다양한 지원책이 눈길을 끕니다'


def source(text='\n\n'.join((LEAD, YOUTH, VOUCHER)), title='달라지는 민생 지원', published='2026-12-04', **extra):
    return {**make_source(title, '가상 기관', url='https://www.example.org/1', published_at=published, text=text), **extra}


def found(comparison):
    """확인할 말 → (상태, 원문 표현)."""
    return {f.point.text: (f.state, f.original) for f in comparison.findings}


class ComparisonTests(unittest.TestCase):
    def test_reported_case_shows_the_youth_passage_next_to_the_general_one(self):
        """koj 제보: '청년층'이 든 문장 옆에 '국민 생활과 밀접한 지원' 구절만 보여 근거가 없는 것처럼 보였다."""
        result = cp.compare(CLAIM, LEAD, [source()])
        self.assertEqual(found(result)['청년층'][0], 'listed')
        self.assertIn(YOUTH, [p.text for p in result.passages])
        self.assertEqual(found(result)['민생'], ('here', ''))
        self.assertEqual(found(result)['2027년도'], ('here', '내년도'))  # 발행일 2026년 기준
        self.assertNotIn('missing', [f.state for f in result.findings])

    def test_next_year_is_not_read_as_a_year_without_a_publication_date(self):
        result = cp.compare(CLAIM, LEAD, [source(published='')])
        self.assertEqual(found(result)['2027년도'][0], 'missing')

    def test_a_wrong_amount_is_not_found_and_the_source_amount_is_shown_beside_it(self):
        result = cp.compare('지역사랑상품권에는 1조 5,000억 원이 투입됩니다', VOUCHER, [source()])
        amount = next(f for f in result.findings if f.point.text == '1조 5,000억 원')
        self.assertEqual(amount.state, 'missing')
        self.assertIn('1조 1500억 원', amount.note)

    def test_a_target_group_missing_from_the_source_is_reported(self):
        result = cp.compare('소상공인에게 월세를 지원합니다', YOUTH, [source()])
        self.assertEqual(found(result)['소상공인'][0], 'missing')

    def test_site_menu_words_are_not_offered_as_evidence(self):
        """수집한 원문에는 '청년정책' 같은 메뉴가 붙어 있다. 정리본에 없는 말은 본문 밖이라고만 알린다."""
        page = source('청년정책\n\n' + LEAD, clean_text=LEAD)
        result = cp.compare(CLAIM, LEAD, [page])
        self.assertEqual(found(result)['청년층'][0], 'outside')
        self.assertEqual(result.passages, ())

    def test_cited_source_comes_first_and_other_sources_are_marked(self):
        cited, other = source(LEAD, '자료 하나'), source(YOUTH, '자료 둘')
        claim = f'{CLAIM} [자료 ID: {cited["source_id"]}].'
        result = cp.compare(claim, LEAD, [other, cited])
        self.assertEqual([(p.source_id, p.cited) for p in result.passages], [(other['source_id'], False)])
        both = cp.compare(claim, '', [other, cited])
        self.assertIn((cited['source_id'], True), [(p.source_id, p.cited) for p in both.passages])

    def test_passages_are_limited_and_never_repeat_the_shown_excerpt(self):
        many = source('\n\n'.join(f'청년 지원 사업 {name}은 청년에게 비용을 지원한다.' for name in '가나다라마바'))
        shown = '청년 지원 사업 가은 청년에게 비용을 지원한다.'
        result = cp.compare('청년에게 비용을 지원하는 사업입니다', shown, [many])
        self.assertLessEqual(len(result.passages), cp.EXTRA_PASSAGES)
        self.assertNotIn(shown, [p.text for p in result.passages])

    def test_same_values_in_different_notation(self):
        for claim, text in (('8조 2,000억 원', '8조 2천억원'), ('5천만 원', '5,000만원'), ('2만 5천 원', '25,000원'), ('6,000명', '6천 명'), ('21만 8,000호', '218,000호'), ('3만 2천 명', '3만 2000명'),
                            ('63%', '63％'), ('7월 3일', '7.3.(금)부터'),
                            ('19~34세', '만 19세 이상 34세 이하'), ('2027년', "'27년 예산"), ('제2회', '2회')):
            with self.subTest(claim=claim, text=text):
                point, = [p for p in cp.points(claim) if p.kind == 'number']
                self.assertTrue(cp.locate(point, text))

    def test_different_values_and_look_alikes_are_not_found(self):
        for claim, text in (('8조 2,000억 원', '8조 5천억 원'), ('5%', '25%'), ('21만 8,000호', '약 8000호'), ('7월 3일', '7월 5일'), ('7월 3일', '7월 중'),
                            ('89조 원', '국가재정법 제89조'), ('3월 5일', '3.5~4.2%'), ('민생', '국민 생활'), ('정의', '업무 과정의 불편'),
                            ('3%', '3%p')):
            with self.subTest(claim=claim, text=text):
                point = cp.points(claim)[0]
                self.assertIsNone(cp.locate(point, text))

    def test_ai_and_its_korean_name_are_found_as_each_other_with_the_source_wording(self):
        for claim, text, wording in (('AI 활용', '인공지능을 쓴다', '인공지능'), ('인공지능을 활용', 'AI를 쓴다', 'AI')):
            with self.subTest(claim=claim):
                self.assertEqual(cp.locate(cp.points(claim)[0], text)[2], wording)

    def test_a_number_before_a_guessed_subheading_break_is_still_checked(self):
        claim = '## 2027년 민생 예산 최근 2028년도 민생 예산이 확정되면서 지원이 늘었습니다'
        self.assertLessEqual({'2027년', '2028년도'}, {p.text for p in cp.points(claim)})

    def test_page_button_lines_are_not_mixed_into_passages_but_short_headings_stay_with_their_line(self):
        """koj 화면: 함께 볼 구절에 '인쇄하기 목록'이 앞뒤 줄과 붙어 나왔다."""
        page = source('정책브리핑 2026.12.11\n\n인쇄하기 목록\n\n' + LEAD + '\n\n◆ 청년\n\n' + YOUTH + '\n\n지원 대상\n\n만 19~34세')
        result = cp.compare('청년 월세 지원은 만 19~34세에게 지급하며 민생 예산이 확정됐습니다', '', [page])
        texts = [p.text for p in result.passages]
        self.assertFalse([t for t in texts if '인쇄' in t or '목록' in t])
        self.assertIn('◆ 청년 ' + YOUTH, texts)
        self.assertIn('지원 대상 만 19~34세', texts)


class CheckLineTests(unittest.TestCase):
    """펼치지 않고 보이는 '확인할 점' 한 줄."""
    def line(self, claim, excerpt, *sources, **options):
        sources = sources or (source(),)
        return sr.check_line(cp.compare(claim, excerpt, sources), sources, **options)

    def test_a_missing_amount_is_named_with_the_source_amount(self):
        line = self.line('지역사랑상품권에는 1조 5,000억 원이 투입됩니다', VOUCHER)
        self.assertIn('원문에서 못 찾음: :orange-background[**1조 5,000억 원**]', line)
        self.assertIn('1조 1500억 원', line)

    def test_a_target_in_another_passage_is_quoted_so_it_can_be_read_without_opening(self):
        line = self.line(CLAIM, LEAD)
        self.assertIn('원문의 다른 곳에 있음: :blue-background[청년층] “청년미래적금 가입 대상을 늘리고', line)

    def test_words_found_only_elsewhere_are_not_reported_as_being_in_this_passage(self):
        line = self.line('상품권 발행이 늘어납니다', LEAD)
        self.assertIn('원문의 다른 곳에 있음', line)
        self.assertNotIn('모두 이 구절에', line)

    def test_a_source_the_sentence_does_not_cite_is_pointed_out(self):
        cited, other = source(LEAD, '자료 하나'), source(YOUTH, '자료 둘')
        self.assertIn('인용하지 않은 자료', self.line(f'{CLAIM} [자료 ID: {cited["source_id"]}].', LEAD, cited, other))

    def test_nothing_flagged_still_asks_for_the_meaning_and_never_suggests_a_verdict(self):
        for unsure in (False, True):
            line = self.line('지역사랑상품권 발행에 1조 1500억 원을 투입합니다', VOUCHER, unsure_identity=unsure)
            self.assertIn('뜻이 같은지', line)
            self.assertEqual(sr.SAME_IDENTITY in line, unsure)
            self.assertNotIn('일치', line)

    def test_long_source_ids_are_numbered_like_the_source_list_and_marks_follow(self):
        first, second = source(LEAD, '자료 하나'), source(VOUCHER, '자료 둘')
        claim = f'앞 문장 [자료 ID: {second["source_id"]}, {first["source_id"]}] 1조 1500억 원 [자료 ID: 모르는-자료].'
        place = claim.index('1조')
        shown, marks = sr.short_citations(claim, [(place, place + 9, 'here')], [first, second])
        self.assertEqual(shown, '앞 문장 [자료 2·1] 1조 1500억 원 [자료 ID: 모르는-자료].')
        self.assertEqual(shown[marks[0][0]:marks[0][1]], '1조 1500억 원'[:9])


class ScreenTests(unittest.TestCase):
    def open(self, root, *sentences):
        item = source()
        draft = ' '.join(f'{text} [자료 ID: {item["source_id"]}].' for text in sentences)
        book = auto_link(build_candidates(draft, [item], '2027년 민생 예산', method=CURRENT_METHOD))
        state = dict(draft=draft, draft_title='2027년 민생 예산', topic='2027년 민생 예산', references='', active_work_id='w1',
                     manual_sources=[item], evidence_candidates=book)
        app = AppTest.from_string(app_source(Path(root), routed=True), default_timeout=30)
        for key, value in deepcopy(state).items():
            app.session_state[key] = value
        app.run()
        app.sidebar.radio(key='workspace_page').set_value('final_simple').run()
        self.assertFalse(app.exception)
        return app, state

    def test_screen_shows_found_and_missing_words_without_touching_judgement_or_evidence(self):
        with TemporaryDirectory() as root, patch('gemini_operating.post_gemini') as post:
            app, state = self.open(root, CLAIM, '지역사랑상품권에는 1조 5,000억 원이 투입됩니다')
            shown = '\n'.join(m.value for m in app.markdown)
            self.assertIn('함께 볼 구절 1', shown)
            self.assertIn('원문에서 못 찾음', shown)
            self.assertIn('1조 1500억 원', shown)
            self.assertEqual(app.session_state['evidence_candidates'], state['evidence_candidates'])
            self.assertEqual(app.session_state[sr.STATE]['rows'], {})  # 앱이 대신 판정하지 않는다
            self.assertTrue(next(b for b in app.button if b.label == '최종 검수 완료').disabled)
            next(b for b in app.button if b.label == '일치').click().run()
            self.assertFalse(app.exception)
            (option, outcome, findings), = app.session_state[sr.STATE]['rows'].values()
            self.assertEqual((outcome, findings), (sr.MATCH, ()))
            post.assert_not_called()

    def test_first_shown_passage_is_the_one_with_most_of_the_sentence_unless_the_app_linked_one(self):
        item = source()
        draft = f'지역사랑상품권에는 1조 1500억 원이 투입됩니다 [자료 ID: {item["source_id"]}].'
        state = dict(draft=draft, draft_title='2027년 민생 예산', manual_sources=[item], evidence_candidates=build_candidates(
            draft, [item], '2027년 민생 예산', method=CURRENT_METHOD))
        fr.synchronize(state)
        row, = sr.fact_rows(state)
        texts = {o[0]: o[2] for o in row['options']}
        self.assertEqual(texts[sr.default_option(row, [item])], VOUCHER)
        linked = next(o[0] for o in row['options'] if o[2] != VOUCHER)
        row.update(selected=linked, options=sorted(row['options'], key=lambda o: o[0] != linked))
        self.assertEqual(sr.default_option(row, [item]), linked)


if __name__ == '__main__':
    unittest.main()

    def test_only_the_pair_one_line_and_buttons_stay_open(self):
        with TemporaryDirectory() as root, patch('gemini_operating.post_gemini') as post:
            app, state = self.open(root, CLAIM, '지역사랑상품권에는 1조 5,000억 원이 투입됩니다')
            folded = [m.value for box in app.expander for m in box.markdown]
            visible = '\n'.join(m.value for m in app.markdown if m.value not in folded)
            self.assertEqual(visible.count('**확인할 점**'), 2)
            self.assertIn('원문에서 못 찾음: :orange-background[**1조 5,000억 원**]', visible)
            self.assertNotIn('함께 볼 구절', visible)
            self.assertIn('함께 볼 구절 1', '\n'.join(folded))
            self.assertNotIn(state['manual_sources'][0]['source_id'], visible)  # 긴 자료 ID는 화면에서만 [자료 1]로
            self.assertEqual(app.session_state['draft'], state['draft'])
            details = [box for box in app.expander if box.label == '자세히 보기']
            self.assertEqual([[s.label for s in box.selectbox] for box in details], [['비교할 원문 구절']] * 2)
            self.assertFalse(post.called)

    def test_changing_the_passage_inside_the_folded_box_changes_the_pair_and_clears_the_verdict(self):
        with TemporaryDirectory() as root:
            app, _ = self.open(root, CLAIM)
            next(b for b in app.button if b.label == '일치').click().run()
            self.assertEqual(len(app.session_state[sr.STATE]['rows']), 1)
            choice = next(s for s in app.selectbox if s.label == '비교할 원문 구절')
            shown = [m.value for m in app.markdown]
            other = next(o for o in choice.options if o != choice.value and not o.startswith('원문 전체'))
            choice.select(other).run()
            self.assertFalse(app.exception)
            self.assertEqual(app.session_state[sr.STATE]['rows'], {})
            self.assertNotEqual([m.value for m in app.markdown], shown)

    def test_a_sentence_whose_candidates_have_none_of_its_words_opens_on_the_closest_passage(self):
        item, other = source(), source('도로 공사 일정은 추후 안내합니다.', '도로 공사')
        draft = f'상품권 발행이 늘어납니다 [자료 ID: {item["source_id"]}].'
        book = auto_link(build_candidates(draft, [other, item], '2027년 민생 예산', method=CURRENT_METHOD))
        state = dict(draft=draft, draft_title='', topic='2027년 민생 예산', manual_sources=[other, item], evidence_candidates=book)
        row, = sr.fact_rows(state)
        self.assertEqual(sr.default_option(row, [other, item]), sr.FULL_PREFIX + item['source_id'])
