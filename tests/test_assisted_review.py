"""AI 대조를 통과한 문장을 버튼 한 번으로 '일치' 처리하는 규칙(assisted_review·simple_review) 오프라인 테스트.

AI 답은 미리 만든 값으로 넣는다. 외부 호출 없음. AI 답을 받는 과정은 test_subscription_review가 확인한다."""
from copy import deepcopy
import os
from pathlib import Path
import threading
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
import assisted_review as assisted
from case_evidence import auto_link
from evidence_candidates import CURRENT_METHOD, build_candidates
import final_review as fr
import final_review_record as record
from manual_sources import make_source
import review_providers as rp
import review_scope
from review_scope_records import HISTORY
import simple_review as sr
import subscription_review as sub
from test_final_review_record import CONTENT_KEYS, reopened, saved_file, work_state
from test_inline_edit import edit_like_app
from test_simple_review import finish_everything, issues_of
from test_simplify_2d import FIXTURE, make_state

SUPPORT, CONTRADICT, OMIT = 'supports_in_context', 'contradicts_in_context', 'omits_qualifications'
ON = {sub.ENV_SWITCH: 'claude_cli'}
REASON = '숫자가 다릅니다 <b> www.example.org $x$ :fire:'


def rows_of(state):
    return sr.fact_rows(state, issues_of(state))


def sid_of(row):
    return row['sentence']['sentence_id']


def opine(state, row, outcome=SUPPORT, *, option=None, conflicts=(), missing=()):
    """AI가 이 문장의 구절 하나(기본: 앱이 고른 근거)에 답한 상태."""
    option = option or row['selected'] or next(o[0] for o in row['options'] if o[3] != 'full')
    sub.opinions(state, rp.CLAUDE_CLI)['items'][sid_of(row)] = dict(
        entries=[dict(candidate_id=option, outcome=outcome, reason='가상 이유', missing=list(missing),
                      source_title='가상 자료', quotes=['가상 인용'])], conflicts=list(conflicts), at='')


class AssistedCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ON))

    def ready(self, state, judged=()):
        return assisted.check(state, rows_of(state), judged)

    def assert_left_out(self, state, row, reason):
        """묶음에 들어가지 않고, 사람이 볼 이유가 붙는다."""
        checked = self.ready(state)
        self.assertNotIn(sid_of(row), checked.ready)
        self.assertIn(reason, ' '.join(checked.notes[sid_of(row)]))


class PassRuleTests(AssistedCase):
    def test_only_sentences_the_ai_found_nothing_wrong_with_are_bundled(self):
        state = make_state()
        rows = rows_of(state)
        opine(state, rows[0])
        opine(state, rows[1], CONTRADICT)
        opine(state, rows[2], OMIT, missing=['period'])
        opine(state, rows[3], conflicts=['금액이 다름'])
        opine(state, rows[4], 'insufficient_evidence')
        checked = self.ready(state)  # 나머지 문장은 AI 의견이 없음(보낼 수 없음·실패·형식 오류)
        self.assertEqual(checked.ready, {sid_of(rows[0]): rows[0]['selected']})
        self.assertEqual(set(checked.notes), {sid_of(row) for row in rows[1:5]})

    def test_every_real_sentence_passes_when_the_ai_agrees(self):
        # 앱 점검이 지나치게 엄격하면 묶음이 비어 사람이 결국 전부 보게 된다(실제 게시 글로 확인).
        state = make_state()
        for row in rows_of(state):
            opine(state, row)
        self.assertEqual(len(self.ready(state).ready), len(rows_of(state)))

    def test_a_wrong_number_or_date_is_left_out_even_when_the_ai_agrees(self):
        for right, wrong in (('63%', '36%'), ('2025년 12월', '2025년 11월')):
            with self.subTest(wrong):
                state = make_state(FIXTURE['draft_body'].replace(right, wrong))
                row = next(r for r in rows_of(state) if wrong in r['sentence']['text'])
                for option in row['options']:  # AI가 어느 구절을 근거로 들어도
                    opine(state, row, option=option[0])
                    self.assert_left_out(state, row, '앱 점검에 걸려')

    def test_the_app_rules_catch_what_the_ai_missed(self):
        survey = make_source('가상 이용 조사', '가상 기관', url='https://www.example.org/1', published_at='2026-12-01',
                             text='가상 이용 조사 응답자는 1,200명으로 지난해보다 늘었습니다.\n'
                                  '가상 이용 조사에서 응답자의 63%가 만족한다고 답했습니다.')
        other = make_source('가상 센터 소식', '가상 센터', url='https://www.example.org/2', published_at='2026-12-01',
                            text='가상 이용 조사 응답자는 1,200명이었습니다.')
        for claim, cited, excerpt, reason in (
                ('가상 이용 조사 응답자는 1,200명으로 지난해보다 늘었습니다', survey, '늘었습니다', ''),
                ('가상 이용 조사 응답자는 1,300명으로 지난해보다 늘었습니다', survey, '늘었습니다', '없는 숫자·날짜'),
                ('가상 이용 조사 응답자는 1,200명으로 지난해보다 줄었습니다', survey, '늘었습니다', '늘었는지 줄었는지'),
                ('부산 시민이 참여한 가상 이용 조사에서 응답자의 63%가 만족한다고 답했습니다', survey, '63%', '구절에 없는 대상: 시민'),
                ('가상 이용 조사 응답자는 1,200명입니다', other, '늘었습니다', '인용한 자료가 아닌')):
            with self.subTest(claim):
                draft = f'{claim} [자료 ID: {cited["source_id"]}].'
                sources = [survey, other]
                state = dict(draft=draft, draft_title='가상 이용 조사', topic='가상', references='', active_work_id='w1',
                             manual_sources=sources, evidence_candidates=auto_link(
                                 build_candidates(draft, sources, '가상 이용 조사', method=CURRENT_METHOD)))
                row, = rows_of(state)
                opine(state, row, option=next(o[0] for o in row['options'] if excerpt in o[2]))
                if reason:
                    self.assert_left_out(state, row, reason)
                else:
                    self.assertEqual(set(self.ready(state).ready), {sid_of(row)})

    def test_a_sentence_the_app_already_doubts_is_left_out(self):
        state = make_state()
        row = next(r for r in rows_of(state) if r['selected'])
        opine(state, row)
        state[fr.DOUBTS] = {(row['sentence']['text'], (row['selected'],)): CONTRADICT}
        self.assert_left_out(state, row, '의심 사항')

    def test_nothing_is_bundled_while_the_switch_is_off(self):
        state = make_state()
        opine(state, rows_of(state)[0])
        with patch.dict(os.environ):
            os.environ.pop(sub.ENV_SWITCH)
            self.assertEqual(self.ready(state), assisted.Checked({}, {}))


class RecordTests(AssistedCase):
    """AI가 모든 문장에 동의한 상태에서 묶음 처리와 기록."""

    def setUp(self):
        super().setUp()
        self.state = work_state()
        finish_everything(self.state)  # 출처·상충·마무리까지 누른 상태에서 문장 판정만 지운다
        self.epoch = fr.synchronize(self.state).epoch
        self.state[sr.STATE]['rows'] = {}
        self.rows = rows_of(self.state)
        for row in self.rows:
            opine(self.state, row)

    def judged(self):
        return sr.judged_rows(self.state[sr.STATE], self.rows)

    def accept(self):
        ready = self.ready(self.state, self.judged()).ready
        self.assertTrue(ready)
        self.assertTrue(sr.accept_assisted(self.state, self.epoch, ready))
        return ready

    def test_one_click_matches_only_what_no_person_has_judged(self):
        own = sid_of(self.rows[0])
        self.assertTrue(sr.set_row(self.state, self.epoch, own, self.rows[0]['selected'], sr.FIX))
        ready = self.accept()
        self.assertEqual(set(ready), {sid_of(r) for r in self.rows[1:]})
        judged = self.judged()
        self.assertEqual(judged[own][1], sr.FIX)
        self.assertEqual({judged[sid][:2] for sid in ready}, {(option, sr.MATCH) for option in ready.values()})
        self.assertEqual(self.state[sr.STATE]['assisted'], sorted(ready))
        self.assertTrue(sr.undo_assisted(self.state, self.epoch))
        self.assertEqual(set(self.judged()), {own})

    def test_the_click_is_refused_when_the_screen_was_out_of_date(self):
        shown = self.ready(self.state).ready
        opine(self.state, self.rows[0], CONTRADICT)  # 화면을 그린 뒤 의견이 달라짐
        self.assertFalse(sr.accept_assisted(self.state, self.epoch, shown))
        self.assertEqual(self.judged(), {})
        self.state['draft'] += ' 고침'
        self.assertFalse(sr.accept_assisted(self.state, self.epoch, shown))

    def test_the_final_record_tells_who_compared_what(self):
        for row in self.rows[:2]:
            self.assertTrue(sr.set_row(self.state, self.epoch, sid_of(row), row['selected'], sr.MATCH))
        ready = self.accept()
        self.assertEqual(sr.commit(self.state, self.epoch), (True, 'recorded'))
        basis = fr.synchronize(self.state).reviews['source'].basis
        self.assertIn(f'사람이 직접 대조 2건, 구독 AI 대조 후 사람이 한 번에 처리 {len(ready)}건', basis)
        self.assertNotIn('사람 대조 일치', basis)

    def test_a_sentence_left_out_still_blocks_completion(self):
        opine(self.state, self.rows[0], CONTRADICT)
        self.accept()
        ok, message = sr.commit(self.state, self.epoch)
        self.assertFalse(ok)
        self.assertIn('② 문장 대조 1건', message)

    def test_a_later_doubt_removes_only_a_match(self):
        match, fix = self.rows[:2]
        self.assertTrue(sr.set_row(self.state, self.epoch, sid_of(match), match['selected'], sr.MATCH))
        self.assertTrue(sr.set_row(self.state, self.epoch, sid_of(fix), fix['selected'], sr.FIX))
        self.assertTrue(sr.doubt_match(self.state, self.epoch, sid_of(match)))
        self.assertFalse(sr.doubt_match(self.state, self.epoch, sid_of(fix)))
        self.assertEqual({sid: v[1] for sid, v in self.judged().items()}, {sid_of(fix): sr.FIX})

    def test_a_sentence_once_judged_wrong_never_joins_the_bundle_again(self):
        """반려하면 판정은 비지만, 사람이 틀렸다고 한 문장을 AI가 괜찮다고 해서 '일치'로 묶으면 안 된다."""
        wrong = self.rows[0]
        self.assertTrue(sr.set_row(self.state, self.epoch, sid_of(wrong), wrong['selected'], sr.FIX))
        self.accept()
        work = saved_file(self.state)
        self.assertEqual(sr.commit(self.state, self.epoch), (True, 'rejected'))
        self.assert_left_out(self.state, wrong, '"수정 필요"로 판정한 문장')
        self.assertEqual(assisted.fixed_ids(self.state, self.rows), {sid_of(wrong)})  # 이 문장은 AI에 다시 보내지도 않는다

        data = saved_file(self.state)  # 저장하고 다시 열어도 같다
        again = reopened(data)
        record.restore(again, data)
        self.assertEqual(assisted.fixed_ids(again, rows_of(again)), {sid_of(wrong)})
        older = deepcopy(work)
        older['v0.2'][record.KEY].pop('fixed')  # 이 칸이 없던 때 저장한 파일: 남은 '수정 필요' 판정에서 되살린다
        again = reopened(older)
        self.assertEqual(record.restore(again, older), record.RESTORED)
        self.assertEqual(assisted.fixed_ids(again, rows_of(again)), {sid_of(wrong)})
        for broken in ([10 ** 6], 'x', [True]):
            forged = deepcopy(data)
            forged['v0.2'][record.KEY]['fixed'] = broken
            self.assertEqual(record.restore(reopened(forged), forged), record.IGNORED)

        edited = dict(self.state, draft=self.state['draft'].replace('선보였습니다', '공개했습니다'))
        self.assertNotEqual(edited['draft'], self.state['draft'])
        edited['evidence_candidates'] = auto_link(build_candidates(
            edited['draft'], edited['manual_sources'], edited['draft_title'], method=CURRENT_METHOD))
        self.assertEqual(assisted.fixed_ids(edited, rows_of(edited)), set())  # 글을 고치면 새 문장이다

        epoch = fr.synchronize(self.state).epoch
        self.assertTrue(sr.set_row(self.state, epoch, sid_of(wrong), wrong['selected'], sr.MATCH))
        self.assertEqual(assisted.fixed_ids(self.state, self.rows), set())  # 사람이 직접 '일치'로 바꾸면 풀린다

    def test_judging_by_hand_afterwards_counts_as_a_person(self):
        self.accept()
        row = self.rows[0]
        self.assertTrue(sr.set_row(self.state, self.epoch, sid_of(row), row['selected'], sr.MATCH))
        self.assertNotIn(sid_of(row), self.state[sr.STATE]['assisted'])
        self.assertEqual(len(self.state[sr.STATE]['assisted']), len(self.rows) - 1)

    def test_editing_a_sentence_drops_the_opinions_but_keeps_the_mark(self):
        texts = {sid_of(r): r['sentence']['text'] for r in self.rows}
        marked = {texts[sid] for sid in self.accept()}
        _, carried = edit_like_app(self.state, self.rows[0]['number'])
        self.assertTrue(carried)
        self.assertEqual(sub.opinions(self.state, rp.CLAUDE_CLI)['items'], {})
        self.assertEqual(self.ready(self.state).ready, {})
        data = self.state[sr.STATE]
        self.assertEqual(set(data['assisted']), set(data['rows']))  # 이어받은 판정도 AI 대조 후 처리로 남는다
        kept = {r['sentence']['text'] for r in rows_of(self.state) if sid_of(r) in data['assisted']}
        self.assertTrue(kept and kept <= marked)

    def test_the_mark_is_saved_with_the_work_and_a_forged_one_is_refused(self):
        ready = self.accept()
        data = saved_file(self.state)
        again = reopened(data)
        record.restore(again, data)
        self.assertEqual(again[sr.STATE]['assisted'], sorted(ready))
        self.assertEqual(sr.commit(again, fr.synchronize(again).epoch), (True, 'recorded'))
        self.assertIn('구독 AI 대조 후', fr.synchronize(again).reviews['source'].basis)

        forged = deepcopy(data)
        saved = forged['v0.2'][record.KEY]['progress']
        saved['rows'][next(iter(ready))][1] = sr.FIX  # '수정 필요'에 AI 대조 표시가 붙을 수는 없다
        again = reopened(forged)
        record.restore(again, forged)
        self.assertNotIn(sr.STATE, again)

    def test_work_without_the_mark_is_saved_in_the_previous_format(self):
        for row in self.rows:
            self.assertTrue(sr.set_row(self.state, self.epoch, sid_of(row), row['selected'], sr.MATCH))
        data = saved_file(self.state)
        self.assertNotIn('assisted', data['v0.2'][record.KEY]['progress'])
        self.assertNotIn('fixed', data['v0.2'][record.KEY])
        again = reopened(data)
        record.restore(again, data)
        self.assertEqual(len(again[sr.STATE]['rows']), len(self.rows))


def two_sources(draft, first, second, title='가상 최저임금'):
    """원고 문장은 첫 자료를 인용한다."""
    sources = [make_source('가상 급여 안내', '가상 기관', url='https://www.example.org/1', published_at='2026-12-01', text=first),
               make_source('가상 급여 계산법', '가상 신문', url='https://www.example.org/2', published_at='2026-12-02', text=second)]
    draft = '\n\n'.join(f'{claim} [자료 ID: {sources[0]["source_id"]}].' for claim in draft)
    state = dict(draft=draft, draft_title=title, topic='가상', references='', active_work_id='w1', manual_sources=sources,
                 evidence_candidates=auto_link(build_candidates(draft, sources, title, method=CURRENT_METHOD)))
    fr.synchronize(state)
    return state


class NearCopyTests(AssistedCase):
    """AI가 통과시킨 문장이 원문과 거의 같으면 걸지 않는다. 값이 다르면 그대로 건다(12/29 koj 선택)."""

    CLAIM = '하루 8시간씩 주 5일 근무하는 근로자의 가상 환산 시급은 12,840원입니다'

    def reason(self, claim, excerpt, kind='review', text=None):
        source = make_source('가상 급여 안내', '가상 기관', url='https://www.example.org/1', published_at='2026-12-01', text=text or excerpt)
        start = source['text'].index(excerpt)
        row = dict(sentence=dict(text=f'{claim}.', candidates=[], review_candidates=[
            dict(candidate_id='c', start=start, end=start + len(excerpt))]))
        return assisted.app_reason(row, ('c', '', excerpt, kind, source['source_id']), [source])

    def test_a_near_copy_passes_even_when_the_app_could_not_name_the_programme(self):
        copy = '가상 최저시급은 10,700원이며, 하루 8시간씩 주 5일 근무하면서 일하는 근로자의 가상 환산 시급은 12,840원입니다.'
        self.assertEqual(self.reason(self.CLAIM, copy), '')
        for wrong in ('12,480원', '8,560원'):
            self.assertTrue(self.reason(self.CLAIM.replace('12,840원', wrong), copy), wrong)
        self.assertTrue(self.reason(self.CLAIM.replace('8시간', '4시간'), copy))

    def test_a_passage_about_something_else_is_still_held(self):
        self.assertIn('같은 사업·제도', self.reason('가상 월세 지원은 월 20만 원입니다', '가상 교통비는 청소년에게 월 20만 원을 돌려줍니다.'))

    def test_a_denial_in_the_other_half_of_the_passage_does_not_count(self):
        claim = '새로운 가상 최저임금은 2027년 1월 1일부터 12월 31일까지 적용됩니다'
        self.assertEqual(self.reason(claim, '새로운 가상 최저임금은 2027년 1월 1일부터 12월 31일까지 적용되며, 업종에 따른 차등 적용은 없습니다.'), '')
        self.assertIn('제외', self.reason(claim, '새로운 가상 최저임금은 2027년 1월 1일부터 12월 31일까지 적용되지 않습니다.'))
        self.assertTrue(self.reason(claim.replace('적용됩니다', '적용되지 않습니다'), '새로운 가상 최저임금은 2027년 1월 1일부터 12월 31일까지 적용되며, 업종에 따른 차등 적용은 없습니다.'))

    def test_a_denial_is_compared_with_the_half_about_the_same_people(self):
        """옆 토막의 '있으며'에 맞추어 '할 수 없다'를 '할 수 있다'로 뒤집은 문장이 통과하면 안 된다(12/29 독립 검토)."""
        for passage, claim, flipped in (
                ('서울에 사는 가상 청년은 온라인으로 월세 지원을 신청할 수 있으며, 부산에 사는 가상 청년은 온라인으로 월세 지원을 신청할 수 없습니다.',
                 '부산에 사는 가상 청년은 온라인으로 월세 지원을 신청할 수 없습니다', ('없습니다', '있습니다')),
                ('가상 최저임금은 정규직 근로자에게 그대로 적용되며, 가상 최저임금은 수습 중인 근로자에게 그대로 적용되지 않습니다.',
                 '가상 최저임금은 수습 중인 근로자에게 그대로 적용되지 않습니다', ('적용되지 않습니다', '적용됩니다')),
                ('전통시장 가상 상인은 가상 지원 대상에 포함됩니다. 유흥업소 가상 상인은 가상 지원 대상에 포함되지 않습니다.',
                 '유흥업소 가상 상인은 가상 지원 대상에 포함되지 않습니다', ('포함되지 않습니다', '포함됩니다'))):
            with self.subTest(claim):
                self.assertEqual(self.reason(claim, passage), '')
                self.assertTrue(self.reason(claim.replace(*flipped), passage))
                self.assertTrue(self.reason(claim.replace(*flipped), passage, 'candidate'))

    def test_a_value_taken_from_another_place_in_the_passage_is_held(self):
        """AI가 놓쳐도, 구절에 함께 있는 다른 값으로 바뀐 문장은 묶음에 넣지 않는다(12/29 집 PC에서 찾은 구멍)."""
        cases = [
            ('가상 최저시급은 10,700원이며, 하루 8시간씩 주 5일 근무하는 근로자의 가상 환산 시급은 12,840원입니다.',
             self.CLAIM, ('12,840원', '10,700원')),
            ('가상 최저임금은 2026년 시급 10,320원에서 2027년 시급 10,700원으로 380원 오릅니다.',
             '가상 최저임금은 2026년 시급 10,320원에서 2027년 시급 10,700원으로 380원 오릅니다', ('10,320원', '10,700원')),
            ('가상 위원회는 7월 14일 가상 안을 의결했고, 가상 장관은 8월 5일 가상 고시 제60호로 최종 고시했습니다. 가상 고시 제55호는 폐지합니다.',
             '가상 장관은 8월 5일 가상 고시 제60호로 최종 고시했습니다', ('8월 5일', '7월 14일')),
            ('가상 위원회는 7월 14일 가상 안을 의결했고, 가상 장관은 8월 5일 가상 고시 제60호로 최종 고시했습니다. 가상 고시 제55호는 폐지합니다.',
             '가상 장관은 8월 5일 가상 고시 제60호로 최종 고시했습니다', ('제60호', '제55호')),
            ('가상 위원회는 근로자위원, 사용자위원, 공익위원 각 9명씩 총 27명으로 구성됩니다.',
             '가상 위원회는 근로자위원, 사용자위원, 공익위원 각 9명씩 총 27명으로 구성됩니다', ('9명', '27명')),
        ]
        for passage, claim, (one, two) in cases:
            swapped = claim.replace(one, '*').replace(two, one).replace('*', two)
            with self.subTest(swapped):
                self.assertEqual(self.reason(claim, passage), '')
                self.assertTrue(self.reason(swapped, passage))
                self.assertTrue(self.reason(swapped, passage, 'candidate'))

    def test_the_name_right_before_the_value_belongs_to_that_value(self):
        passage = '2027년 가상 최저시급은 10,700원이며, 하루 8시간씩 주 5일 근무하는 근로자의 주휴수당 포함 가상 환산 시급은 12,840원입니다.'
        claim = '하루 8시간씩 주 5일 근무하는 근로자의 주휴수당 포함 가상 환산 시급은 12,840원입니다'
        self.assertEqual(self.reason(claim, passage), '')
        self.assertIn('12,840원', self.reason(claim.replace('주휴수당 포함 가상 환산 시급은', '가상 최저시급은'), passage))

    def test_a_near_copy_with_one_different_word_is_held(self):
        passage = '가상 의무를 어긴 사업주에게는 100만 원 이하의 가상 과태료가 부과됩니다.'
        claim = '가상 의무를 어긴 사업주에게는 100만 원 이하의 가상 과태료가 부과됩니다'
        self.assertEqual(self.reason(claim, passage), '')
        self.assertIn('벌금', self.reason(claim.replace('과태료가', '벌금이'), passage))

    def test_a_near_copy_about_other_people_is_held(self):
        """구절에 없는 대상으로 바꾼 문장은 거의 같은 글이어도 직접 본다(12/30 재검토)."""
        for one, other in (('초등학생', '고등학생'), ('초등학생', '학생'), ('신규 가입자', '기존 가입자'), ('일반 신청자', '우선 신청자'),
                           ('1유형 참여자', '2유형 참여자'), ('소득이 낮은 가구', '소득이 높은 가구')):
            claim = f'{one}는 가상 온라인 창구에서 매월 최대 20만 원까지 교통비 지원을 받습니다'
            with self.subTest(other):
                self.assertEqual(self.reason(claim, claim + '.'), '')
                self.assertTrue(self.reason(claim.replace(one, other), claim + '.'))

    def test_a_number_must_be_in_the_passage_itself(self):
        paid = '가상 회의에서 위원 27명 중 27명이 참여해 가상 안을 가결했습니다.'
        for wrong in ('제12차', '제14차'):
            self.assertIn(wrong, self.reason(f'{wrong} ' + paid[:-1], paid, 'candidate', '제12차 제14차\n' + paid))

    def test_a_dated_sentence_is_sent_with_the_passages_on_the_screen(self):
        self.enterContext(patch.object(sub, '_verify_public', lambda root, rows: None))
        text = '가상 최저임금은 2026년 8월 5일 가상 고시 제2026-60호로 최종 고시됐습니다.'
        state = two_sources(['가상 최저임금은 2026년 8월 5일 가상 고시 제2026-60호로 최종 고시되었습니다'],
                            text + '\n가상 시행일은 2027년 1월 1일입니다.', '관계없는 다른 글입니다.')
        rows = rows_of(state)
        (job,), skipped = sub.prepare(state, rows, None, rp.CLAUDE_CLI)
        self.assertEqual(skipped, {})
        sent = {c['candidate_id'] for claim in job['prepared']['input']['claims'] for c in claim['candidates']}
        self.assertLessEqual(sent, {o[0] for o in rows[0]['options']})


class ConflictTests(AssistedCase):
    """'자료 간 상충'도 AI 대조 때 함께 묻고, AI가 괜찮다고 본 것은 버튼 한 번에 처리한다(12/29 koj 요청)."""

    CLAIM = '하루 8시간씩 주 5일 근무하는 가상 근로자의 환산 시급은 12,840원입니다'
    OTHER = '하루 4시간씩 주 5일 근무하는 가상 근로자의 환산 시급은 6,420원입니다.'

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(sub, '_verify_public', lambda root, rows: None))
        self.state = two_sources([self.CLAIM], self.CLAIM + '.', self.OTHER)
        self.row, = rows_of(self.state)

    def view(self):
        pairs, count = sr.selected_pairs(self.state)
        shown = sr.comparison_coverage(self.state, pairs, count, None, None)[0]
        return sr.conflicts_now(self.state, shown, issues_of(self.state))

    def answer(self, outcome):
        """화면과 같은 순서로 상충 의심 구절을 묻고, 미리 만든 답을 넣는다."""
        judged = {sid_of(self.row)}
        jobs, _ = sub.prepare(self.state, rows_of(self.state), None, rp.CLAUDE_CLI, judged, self.view().asked)
        self.assertEqual([job['kind'] for job in jobs], [sub.RIVALS])
        for job in jobs:
            self.assertIn(self.OTHER, job['prompt'].decode('utf-8'))
            sub.store(self.state, rp.CLAUDE_CLI, job, dict(ai_result=dict(source_relations=[], assessments=[
                dict(sentence_id=c['sentence_id'], candidate_id=k['candidate_id'], outcome=outcome, missing_dimensions=[],
                     reason='가상 이유', citations=[]) for c in job['prepared']['input']['claims'] for k in c['candidates']])))

    def test_only_what_the_ai_cleared_is_folded(self):
        before = self.view()
        self.assertTrue(before.pairs or before.lines)
        self.assertFalse(sr.conflicts_clear(self.state, before))  # AI가 보기 전에는 한 번에 처리하지 않는다
        for outcome, clear in (('insufficient_evidence', True), (CONTRADICT, False), ('undetermined', False), (OMIT, False),
                               (SUPPORT, False)):  # 값이 다른데 같은 내용이라고 하면 믿지 않는다
            with self.subTest(outcome):
                self.state.pop(sub.OPINIONS, None)
                self.answer(outcome)
                view = self.view()
                self.assertEqual(sr.conflicts_clear(self.state, view), clear)
                self.assertEqual((bool(view.pairs), bool(view.settled)), (not clear, clear))
                self.assertEqual(sub.opinions(self.state, rp.CLAUDE_CLI)['items'], {})  # 문장 판정에는 쓰지 않는다

    def test_one_click_records_both_and_undo_takes_both_back(self):
        self.answer('insufficient_evidence')
        opine(self.state, self.row)
        epoch = self.state[fr.STATE].epoch
        ready = self.ready(self.state).ready
        self.assertTrue(sr.accept_assisted(self.state, epoch, ready, conflicts=True))
        data = self.state[sr.STATE]
        self.assertEqual((data['conflicts'], set(data['rows'])), (sr.NO_CONFLICT, set(ready)))
        self.assertTrue(record._progress(data, epoch)['conflicts_assisted'])
        self.assertTrue(sr.undo_assisted(self.state, epoch))
        self.assertEqual((data['conflicts'], data['rows']), ('', {}))
        self.assertTrue(sr.set_conflicts(self.state, epoch, sr.NO_CONFLICT))
        self.assertTrue(sr.undo_assisted(self.state, epoch))
        self.assertEqual(data['conflicts'], sr.NO_CONFLICT)  # 직접 누른 판정은 그대로 둔다
        self.assertNotIn('conflicts_assisted', record._progress(data, epoch))

    def test_the_click_is_refused_while_a_doubt_is_left(self):
        self.answer(CONTRADICT)
        opine(self.state, self.row)
        epoch = self.state[fr.STATE].epoch
        self.assertFalse(sr.accept_assisted(self.state, epoch, self.ready(self.state).ready, conflicts=True))
        self.assertEqual(self.state.get(sr.STATE, {}).get('rows', {}), {})

    def test_a_difference_between_the_ai_s_own_passages_keeps_the_question_open(self):
        self.answer('insufficient_evidence')
        opine(self.state, self.row, conflicts=['금액이 다름'])
        self.assertFalse(sr.conflicts_clear(self.state, self.view()))

    def test_the_ai_saying_same_does_not_fold_passages_that_say_the_opposite(self):
        for mine, other in (('가상 청년 고용률은 지난해보다 1.4% 늘었습니다', '가상 청년 고용률은 지난해보다 1.4% 줄었습니다.'),
                            ('가상 지원금은 소득 100만 원 이상 청년에게 지급합니다', '가상 지원금은 소득 100만 원 이하 청년에게 지급합니다.'),
                            ('가상 청년 월세 지원은 다른 지원금과 함께 받을 수 있습니다', '가상 청년 월세 지원은 다른 지원금과 함께 받을 수 없습니다.')):
            for outcome, clear in ((SUPPORT, False), ('insufficient_evidence', True)):
                with self.subTest(mine, outcome=outcome):
                    self.OTHER = other
                    self.state = two_sources([mine], mine + '.', other)
                    self.row, = rows_of(self.state)
                    self.answer(outcome)
                    self.assertEqual((bool(self.view().pairs), sr.conflicts_clear(self.state, self.view())), (not clear, clear))

    def decided_and_denied(self):
        """두 문장 중 하나는 다른 자료가 부정하지만, 앱의 규칙은 그 짝을 의심하지 않는 상태."""
        fine, denied = '가상 안내 책자는 전국 도서관에서 나누어 줍니다', '가상 위원회는 어제 고시안을 최종 확정했습니다'
        self.state = two_sources([fine, denied], f'{fine}.\n{denied}.', '가상 위원회는 어제 고시안을 최종 확정하지 못했습니다.')
        rows = rows_of(self.state)
        book = next(s for s in self.state['evidence_candidates']['sentences'] if s['sentence_id'] == sid_of(rows[1]))
        rival = next(c['candidate_id'] for c in (*book['candidates'], *book['review_candidates']) if '못했습니다' in c['excerpt'])
        self.assertEqual((self.view().pairs, self.view().lines), ([], []))
        return rows, rival

    def test_a_denial_the_ai_found_in_another_source_is_shown_and_not_cleared(self):
        rows, rival = self.decided_and_denied()
        opine(self.state, rows[0])
        opine(self.state, rows[1], CONTRADICT, option=rival)
        self.assertIn('못했습니다', self.view().pairs[0][1][1])
        ready = self.ready(self.state).ready
        epoch = self.state[fr.STATE].epoch
        self.assertFalse(sr.accept_assisted(self.state, epoch, ready, conflicts=True))
        self.assertTrue(sr.accept_assisted(self.state, epoch, ready))  # 통과한 문장만 처리하는 것은 된다

    def test_conflicts_wait_until_every_sentence_was_read(self):
        rows, _ = self.decided_and_denied()
        opine(self.state, rows[0])  # 둘째 문장은 그만두었거나 답이 버려짐
        epoch = self.state[fr.STATE].epoch
        self.assertFalse(sr.accept_assisted(self.state, epoch, self.ready(self.state).ready, conflicts=True))
        self.assertTrue(sr.set_row(self.state, epoch, sid_of(rows[1]), rows[1]['options'][0][0], sr.MATCH))  # 사람이 직접 봤으면 된다
        ready = self.ready(self.state, {sid_of(rows[1])}).ready
        self.assertTrue(sr.accept_assisted(self.state, epoch, ready, conflicts=True))

    def test_a_conflict_the_ai_finds_later_takes_back_only_the_one_click_verdict(self):
        rows, rival = self.decided_and_denied()
        for row in rows:
            opine(self.state, row)
        epoch = self.state[fr.STATE].epoch
        for late in (dict(outcome=CONTRADICT, option=rival), dict(conflicts=['두 자료가 서로 다름'])):
            with self.subTest(late):
                opine(self.state, rows[1])
                self.assertTrue(sr.undo_assisted(self.state, epoch))
                ready = self.ready(self.state).ready
                self.assertTrue(sr.accept_assisted(self.state, epoch, ready, conflicts=True))
                self.assertFalse(sr.doubt_conflicts(self.state, epoch))
                opine(self.state, rows[1], **late)
                self.assertTrue(sr.doubt_conflicts(self.state, epoch))
                self.assertEqual(self.state[sr.STATE]['conflicts'], '')
                self.assertTrue(sr.set_conflicts(self.state, epoch, sr.NO_CONFLICT))
                self.assertFalse(sr.doubt_conflicts(self.state, epoch))  # 사람이 직접 정한 것은 그대로 둔다
                self.assertTrue(sr.set_conflicts(self.state, epoch, ''))

    def test_another_line_of_the_only_cited_source_is_not_a_conflict_between_sources(self):
        other = '하루 6시간씩 주 5일 근무하는 가상 근로자의 환산 시급은 9,630원입니다.'
        state = two_sources([self.CLAIM], self.CLAIM + '.\n' + other, '관계없는 다른 글입니다.')
        pairs, count = sr.selected_pairs(state)
        view = sr.conflicts_now(state, sr.comparison_coverage(state, pairs, count, None, None)[0], issues_of(state))
        self.assertEqual((view.pairs, view.lines, view.asked), ([], [], []))

    def test_the_same_passage_is_not_asked_twice(self):
        self.answer('insufficient_evidence')
        self.assertEqual(self.view().asked, [])

    def test_the_final_record_and_the_saved_work_say_how_it_was_decided(self):
        state = work_state()
        epoch = finish_everything(state)
        state[sr.STATE]['conflicts_assisted'] = True
        data = saved_file(state)
        again = reopened(data)
        self.assertEqual(record.restore(again, data), record.RESTORED)
        self.assertTrue(again[sr.STATE]['conflicts_assisted'])
        self.assertEqual(sr.commit(state, epoch), (True, 'recorded'))
        self.assertIn('구독 AI 대조 후', state[fr.STATE].reviews['conflicts'].basis)


class ScreenTests(unittest.TestCase):
    """실제 앱 화면에서 버튼을 눌러 가며 확인한다. Claude 실행(execute)만 미리 만든 답으로 바꾼다."""

    def setUp(self):
        self.enterContext(patch.object(sub, '_verify_public', lambda root, rows: None))
        self.execute = self.enterContext(patch.object(sub, 'execute', side_effect=self.answer))
        self.flagged = set()

    def answer(self, job, consent_id, **_):
        claims = job['prepared']['input']['claims']
        return dict(ai_result=dict(source_relations=[], assessments=[
            dict(sentence_id=c['sentence_id'], candidate_id=k['candidate_id'],
                 outcome=CONTRADICT if c['sentence_id'] in self.flagged else SUPPORT, missing_dimensions=[],
                 reason=REASON, citations=[dict(text=k['excerpt']['text'])])
            for c in claims for k in c['candidates']]))

    def open(self, environ, *, commentary=False):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, environ))
        state = make_state()
        if not commentary:
            finish_everything(state)
            state.pop(sr.STATE)
        app = AppTest.from_string(app_source(Path(root), routed=True), default_timeout=60)
        for key, value in state.items():
            app.session_state[key] = value
        app.run()
        app.sidebar.radio(key='workspace_page').set_value('final_simple').run()
        self.assertFalse(app.exception)
        self.total = len(rows_of(make_state()))
        return app

    def click(self, app, label):
        next(b for b in app.button if b.label == label).click().run()
        self.assertFalse(app.exception)

    def finish(self, app):
        """대조가 끝날 때까지 화면을 다시 그린다(실제 화면은 1초마다 스스로 다시 그린다)."""
        while sub.QUEUE in app.session_state:
            app.session_state[sub.QUEUE]['run']._thread.join(30)
            app.run()
            self.assertFalse(app.exception)

    def labels(self, app):
        return [b.label for b in app.button]

    def test_nothing_new_on_the_screen_when_the_switch_is_off(self):
        app = self.open({sub.ENV_SWITCH: ''})
        self.assertNotIn(sub.RUN_LABEL, self.labels(app))
        self.assertEqual(self.labels(app).count('일치'), self.total)

    def test_two_clicks_leave_only_the_flagged_sentence(self):
        flagged = rows_of(make_state())[2]
        self.flagged = {sid_of(flagged)}
        app = self.open(ON)
        self.execute.assert_not_called()  # 화면을 여는 것만으로는 보내지 않는다
        self.assertEqual(self.labels(app).count('일치'), self.total)
        self.click(app, sub.RUN_LABEL)
        self.finish(app)
        self.assertEqual(self.execute.call_count, -(-self.total // sub.MAX_SENTENCES))
        self.assertEqual(app.session_state[sr.STATE]['rows'], {})  # AI 답만으로는 판정되지 않는다
        self.assertEqual(self.labels(app).count('일치'), 1)
        note, = [w.value for w in app.warning if w.value.startswith('AI 확인 필요')]
        self.assertNotIn(REASON, note)  # AI가 쓴 글은 링크·수식·그림문자로 바뀌지 않는 칸(st.text)에만 보인다
        self.assertFalse([m for m in app.markdown if REASON in m.value])
        self.assertTrue([t for t in app.text if REASON in t.value])
        self.assertNotIn(sub.RUN_LABEL, self.labels(app))
        self.click(app, f'AI 통과 문장 {self.total - 1}개 모두 일치 · 상충 없음으로 처리')
        self.assertEqual(app.session_state[sr.STATE]['conflicts'], sr.NO_CONFLICT)
        self.assertEqual(len(app.session_state[sr.STATE]['rows']), self.total - 1)
        self.assertNotIn(sid_of(flagged), app.session_state[sr.STATE]['rows'])
        self.assertTrue(next(b for b in app.button if b.label == '최종 검수 완료').disabled)
        self.click(app, '일치')
        self.assertEqual(len(app.session_state[sr.STATE]['rows']), self.total)
        self.click(app, '되돌리기')
        self.assertEqual(set(app.session_state[sr.STATE]['rows']), {sid_of(flagged)})
        self.assertEqual(app.session_state[sr.STATE]['conflicts'], '')

    def test_other_buttons_can_be_pressed_while_the_ai_is_working(self):
        go = threading.Event()
        self.addCleanup(go.set)
        self.execute.side_effect = lambda job, consent_id, **kwargs: go.wait(30) and self.answer(job, consent_id)
        app = self.open(ON)
        self.click(app, sub.RUN_LABEL)
        self.assertEqual(self.labels(app).count('일치'), 0)  # 끝나면 직접 볼 문장만 나온다
        self.assertIn('그만하기', self.labels(app))
        self.click(app, '상충 있음')
        self.click(app, '상충 없음')
        go.set()
        self.finish(app)
        self.assertEqual(self.execute.call_count, -(-self.total // sub.MAX_SENTENCES))
        self.assertEqual(len(app.session_state[sub.OPINIONS]['items']), self.total)
        self.assertIn(f'AI 통과 문장 {self.total}개 모두 일치로 처리', self.labels(app))

    def test_stop_keeps_what_arrived_and_sends_no_more(self):
        go = threading.Event()
        self.addCleanup(go.set)
        self.execute.side_effect = lambda job, consent_id, **kwargs: go.wait(30) and self.answer(job, consent_id)
        app = self.open(ON)
        self.click(app, sub.RUN_LABEL)
        self.click(app, '그만하기')
        self.assertTrue(self.execute.call_args.kwargs['cancelled']())  # 아직 보내기 전이면 실행 쪽에서도 멈춘다
        self.assertNotIn('그만하기', self.labels(app))
        go.set()
        self.finish(app)
        self.assertEqual(self.execute.call_count, 1)
        self.assertEqual(len(app.session_state[sub.OPINIONS]['items']), sub.MAX_SENTENCES)
        self.assertIn(sub.RUN_LABEL, self.labels(app))

    def test_a_finished_review_is_not_offered_to_the_ai_again(self):
        app = self.open(ON)
        self.assertIn(sub.RUN_LABEL, self.labels(app))
        keys = (*CONTENT_KEYS, fr.STATE, review_scope.STATE, HISTORY)
        state = {key: app.session_state[key] for key in keys if key in app.session_state}
        self.assertEqual(sr.commit(state, finish_everything(state)), (True, 'recorded'))
        for key in (fr.STATE, review_scope.STATE, HISTORY):
            app.session_state[key] = state[key]
        app.run()
        self.assertFalse(app.exception)
        self.assertIn('최종 검수 상태: 검수 완료', [m.value for m in app.markdown])
        self.assertNotIn(sub.RUN_LABEL, self.labels(app))

    def test_the_bundle_waits_for_the_commentary_answer(self):
        app = self.open(ON, commentary=True)
        self.click(app, sub.RUN_LABEL)
        self.finish(app)
        bundled = lambda: [b.label for b in app.button if b.label.startswith('AI 통과 문장')]
        self.assertEqual(bundled(), [])  # 꺼진 버튼 대신 먼저 할 일을 알려 준다
        self.assertTrue(any('먼저 할 일' in w.value for w in app.warning))
        self.click(app, sr.COMMENTARY_LABEL)
        self.assertEqual(len(bundled()), 1)


if __name__ == '__main__':
    unittest.main()
