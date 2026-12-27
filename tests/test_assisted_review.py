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
        self.click(app, f'AI 통과 문장 {self.total - 1}개 모두 일치로 처리')
        self.assertEqual(len(app.session_state[sr.STATE]['rows']), self.total - 1)
        self.assertNotIn(sid_of(flagged), app.session_state[sr.STATE]['rows'])
        self.assertTrue(next(b for b in app.button if b.label == '최종 검수 완료').disabled)
        self.click(app, '일치')
        self.assertEqual(len(app.session_state[sr.STATE]['rows']), self.total)
        self.click(app, '되돌리기')
        self.assertEqual(set(app.session_state[sr.STATE]['rows']), {sid_of(flagged)})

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
