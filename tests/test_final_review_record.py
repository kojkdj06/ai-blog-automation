"""저장 파일에 남는 최종 검수 기록(final_review_record) 오프라인 테스트. 외부 호출 없음."""
from copy import deepcopy
import json
from pathlib import Path
from uuid import uuid4

from streamlit.testing.v1 import AppTest
import unittest
from unittest.mock import patch

from app_test_support import app_source, without_file_autosave
from document_state import new_book
import final_review as fr
import final_review_record as record
import gemini_operating
from recovery import RecoveryStore
import review_scope
from review_scope_records import HISTORY
import simple_review as sr
from storage import read_work_json
from test_gemini_operating import response as gemini_response
from test_semantic_review import response_data
from test_simple_review import ai_answers, doubted, finish_everything, issues_of, judge_doubted, left, status
from test_simplify_1 import SimplifyAppBase
from test_simplify_2d import make_state
from workspace_ui import widget_key

CONTENT_KEYS = ('active_work_id', 'topic', 'references', 'draft_title', 'draft', 'manual_sources',
                'document_states', 'evidence_candidates', 'candidate_widget_epoch')


def work_state():
    state = make_state()
    state['document_states'] = new_book([], state['active_work_id'])
    return state


def saved_file(state):
    """app.save_manual_copy가 만드는 묶음에서 이 기능이 읽는 부분. JSON을 거쳐 파일과 같은 값으로 만든다."""
    data = {'블로그 주제': state['topic'], '참고자료': state['references'], '원고': state['draft'],
            'v0.2': dict(manual_sources=state['manual_sources'], evidence_candidates=state['evidence_candidates'],
                         document_states=state['document_states'], draft_title=state['draft_title'])}
    record.attach(state, data)
    return json.loads(json.dumps(data, ensure_ascii=False))


def reopened(data):
    """새 앱에서 파일을 연 직후의 세션(이전 검수 없음)."""
    meta = data['v0.2']
    return dict(draft=data['원고'], topic=data['블로그 주제'], references=data['참고자료'],
                draft_title=meta['draft_title'], manual_sources=deepcopy(meta['manual_sources']),
                evidence_candidates=deepcopy(meta['evidence_candidates']),
                document_states=deepcopy(meta['document_states']), active_work_id='w1',
                candidate_widget_epoch=str(uuid4()))


def approved_state():
    state = work_state()
    epoch = finish_everything(state)
    assert sr.commit(state, epoch) == (True, 'recorded')
    assert status(state) == 'approved'
    return state


def fail_ai(state):
    state['semantic_epoch'] = 'ai-epoch'
    state['semantic_failure'] = fr.SemanticFailure(fr.review_revision(state), 'ai-epoch', 'result', 'event')
    return fr.synchronize(state)


class SavedReviewTests(unittest.TestCase):
    def test_completed_review_and_scope_decisions_come_back_for_the_same_content(self):
        state = approved_state()
        data = saved_file(state)
        fresh = reopened(data)
        self.assertEqual(status(dict(fresh)), 'hold')  # 기록을 되살리기 전에는 검수 전이다
        self.assertEqual(record.restore(fresh, data), record.RESTORED)
        self.assertEqual(status(fresh), 'approved')
        self.assertEqual(fresh[fr.STATE].reviews, state[fr.STATE].reviews)
        self.assertEqual(fresh[review_scope.STATE].overrides, state[review_scope.STATE].overrides)
        self.assertTrue(fresh[review_scope.STATE].overrides)

    def test_unfinished_judgments_come_back_and_can_be_finished(self):
        state = work_state()
        finish_everything(state)
        sr.set_check(state, fr.synchronize(state).epoch, 'draft', False)
        data = saved_file(state)
        fresh = reopened(data)
        self.assertEqual(record.restore(fresh, data), record.RESTORED)
        self.assertEqual(status(fresh), 'hold')
        session = fr.synchronize(fresh)
        todo, _, judged = sr.progress(fresh, session, issues_of(fresh))
        self.assertEqual(todo, ['③ 최종 원고 확인 확인'])
        self.assertEqual(judged, state[sr.STATE]['rows'])
        self.assertTrue(sr.set_check(fresh, session.epoch, 'draft', True))
        self.assertEqual(sr.commit(fresh, session.epoch), (True, 'recorded'))
        self.assertEqual(status(fresh), 'approved')

    def test_rejection_stays_a_rejection(self):
        state = work_state()
        number = next(n for n, row in enumerate(state['evidence_candidates']['sentences'], 1) if '63%' in row['text'])
        epoch = finish_everything(state, fix_number=number)
        self.assertEqual(sr.commit(state, epoch), (True, 'rejected'))
        data = saved_file(state)
        fresh = reopened(data)
        self.assertEqual(record.restore(fresh, data), record.RESTORED)
        self.assertEqual(status(fresh), 'rejected')

    def test_nothing_is_written_before_a_person_judged_anything(self):
        state = work_state()
        self.assertNotIn(record.KEY, saved_file(state)['v0.2'])
        fr.refresh_view(state)
        self.assertIsNone(record.capture(state))
        data = saved_file(state)
        self.assertNotIn(record.KEY, data['v0.2'])
        self.assertEqual(record.restore(reopened(data), data), '')

    def test_any_content_difference_discards_the_whole_record(self):
        def another_choice(data):
            book = data['v0.2']['evidence_candidates']
            book['selections'].pop(next(iter(book['selections'])))

        changes = {
            '원고 한 글자': lambda d: d.update(원고=d['원고'] + ' '),
            '제목': lambda d: d['v0.2'].update(draft_title=d['v0.2']['draft_title'] + '!'),
            '주제': lambda d: d.update({'블로그 주제': '다른 주제'}),
            '참고자료': lambda d: d.update({'참고자료': '메모'}),
            '자료 정보': lambda d: d['v0.2']['manual_sources'][0].update(publisher='다른 기관'),
            '근거 선택': another_choice,
        }
        original = saved_file(approved_state())
        for name, change in changes.items():
            with self.subTest(name):
                data = deepcopy(original)
                change(data)
                fresh = reopened(data)
                before = dict(fresh)
                self.assertEqual(record.restore(fresh, data), record.IGNORED)
                self.assertEqual(fresh, before)

    def test_damaged_or_forged_record_is_ignored_without_blocking_the_file(self):
        original = saved_file(approved_state())
        commentary = original['v0.2'][record.KEY]['scope'][0]
        fact = next(row for row in original['v0.2']['evidence_candidates']['sentences'] if '63%' in row['text'])
        forged_scope = dict(commentary, start=fact['start'], sentence=fact['text'][:500])
        changes = {
            '목록': lambda r: [],
            '없는 항목 이름': lambda r: dict(r, extra=1),
            '다른 버전': lambda r: dict(r, version=2),
            '참거짓 버전': lambda r: dict(r, version=True),
            '모르는 검수 항목': lambda r: dict(r, reviews={'all': dict(outcome='confirmed', basis='')}),
            '모르는 결과': lambda r: dict(r, reviews={'draft': dict(outcome='approved', basis='')}),
            '근거 없는 직접 검토': lambda r: dict(r, reviews=dict(r['reviews'], source=dict(outcome='manual', basis=' '))),
            '모르는 실패 항목': lambda r: dict(r, failed_items=['privacy']),
            '숫자가 있는 문장을 해설로': lambda r: dict(r, scope=[forged_scope]),
            '문장이 다른 범위 결정': lambda r: dict(r, scope=[dict(commentary, sentence='다른 문장')]),
            '없는 문장 판정': lambda r: dict(r, progress=dict(sources=[], rows={'none': ['x', 'match', []]},
                                                        conflicts=[], checks=[], carried=[])),
            '모르는 진행 값': lambda r: dict(r, progress=dict(sources=[], rows={}, conflicts=['yes', ''], checks=[],
                                                       carried=[])),
            '없는 문장에 대한 AI 의심': lambda r: dict(r, doubts=[[-1, ['c'], 'contradicts_in_context']]),
            '의심이 아닌 AI 의견': lambda r: dict(r, doubts=[[fact['start'], ['c'], 'supports_in_context']]),
            '형식이 다른 AI 의심': lambda r: dict(r, doubts=[[fact['start'], 'c', 'contradicts_in_context']]),
        }
        for name, change in changes.items():
            with self.subTest(name):
                data = deepcopy(original)
                data['v0.2'][record.KEY] = change(data['v0.2'][record.KEY])
                fresh = reopened(data)
                self.assertEqual(record.restore(fresh, data), record.IGNORED)
                self.assertEqual(status(fresh), 'hold')

    def test_restored_quick_checks_are_judged_again_by_the_current_rules(self):
        """저장된 '확인' 표시가 있어도, 앱이 지금 막는 항목이면 되살아나지 않는다."""
        state = work_state()
        session = fr.synchronize(state)
        state[fr.STATE] = fr.replace(session, reviews={item: fr.ItemReview('confirmed') for item in fr.ITEMS})
        data = saved_file(state)
        fresh = reopened(data)
        self.assertEqual(record.restore(fresh, data), record.RESTORED)
        self.assertEqual(status(fresh), 'hold')
        self.assertNotIn('source', fresh[fr.STATE].reviews)  # 근거가 연결되지 않은 문장이 남아 있다

    def test_unresolved_ai_failure_is_never_turned_into_a_clean_pause(self):
        state = approved_state()
        fail_ai(state)
        self.assertEqual(status(state), 'hold')
        self.assertNotIn(record.KEY, saved_file(state)['v0.2'])  # 실패를 알릴 수 없으니 판정도 남기지 않는다
        epoch = fr.synchronize(state).epoch
        for item in fr.EVIDENCE_ITEMS:
            self.assertTrue(fr.apply_action(state, epoch, item, 'manual', '원문을 직접 대조함'))
        self.assertEqual(status(state), 'approved')
        data = saved_file(state)
        fresh = reopened(data)
        self.assertEqual(record.restore(fresh, data), record.RESTORED)
        self.assertEqual(status(fresh), 'approved')
        epoch = fr.synchronize(fresh).epoch
        self.assertTrue(fr.apply_action(fresh, epoch, 'numbers', 'clear'))
        self.assertTrue(fr.apply_action(fresh, epoch, 'numbers', 'confirmed'))
        self.assertEqual(status(fresh), 'hold')  # 실패했던 항목은 되살린 뒤에도 직접 검토해야 통과한다

    def test_reviewing_every_failed_item_by_hand_is_enough_to_save(self):
        """안내대로 실패 항목을 모두 직접 기록했으면, 개인정보 확인 같은 다른 항목이 남아 있어도 저장된다."""
        state = approved_state()
        fail_ai(state)
        epoch = fr.synchronize(state).epoch
        self.assertTrue(fr.apply_action(state, epoch, 'privacy', 'clear'))
        for item in sorted(fr.EVIDENCE_ITEMS):
            self.assertTrue(record.withheld(state))
            self.assertNotIn(record.KEY, saved_file(state)['v0.2'])
            self.assertTrue(fr.apply_action(state, epoch, item, 'manual', '원문을 직접 대조함'))
        self.assertFalse(record.withheld(state))
        data = saved_file(state)
        fresh = reopened(data)
        self.assertEqual(record.restore(fresh, data), record.RESTORED)
        self.assertEqual(status(fresh), 'hold')
        self.assertTrue(fr.apply_action(fresh, fr.synchronize(fresh).epoch, 'privacy', 'confirmed'))
        self.assertEqual(status(fresh), 'approved')

    def test_an_ai_doubt_and_the_judgments_made_on_it_survive_every_save(self):
        """독립 검토 재현: 저장하면 AI 경고가 사라지고, 경고를 보기 전에 누른 '일치'로 검수를 마칠 수 있었다."""
        def reopen(state):
            data = saved_file(state)
            fresh = reopened(data)
            self.assertEqual(record.restore(fresh, data), record.RESTORED)
            return fresh

        def new_id(state):
            self.assertTrue(record.rebind(state, 'w2', new_book([], 'w2')))
            state.pop('semantic_result')  # semantic_session은 작업 ID가 바뀌면 AI 결과를 지운다
            return state

        for name, save in (('다시 열기', reopen), ('새 작업 저장', new_id)):
            for seen in (False, True):
                with self.subTest(name, seen=seen):
                    state = work_state()
                    finish_everything(state)
                    ai_answers(state, 'contradicts_in_context', relation='potential_conflict')
                    if seen:
                        judge_doubted(state)
                    waiting = [] if seen else ['② 문장 대조 1건', '② 자료 간 상충 확인']
                    self.assertEqual(left(state), waiting)
                    state = save(state)
                    self.assertNotIn('semantic_result', state)
                    self.assertEqual(left(state), waiting)
                    self.assertEqual(['63%' in row['sentence']['text'] for row in doubted(state)], [True])
                    self.assertEqual(sr.commit(state, fr.synchronize(state).epoch)[0], seen)

    def test_a_doubt_raised_after_the_approval_is_still_shown_after_reopening(self):
        state = approved_state()
        ai_answers(state, 'contradicts_in_context')
        self.assertEqual(status(state), 'approved')  # 사람이 원문과 직접 대조해 기록한 검수는 유지된다
        data = saved_file(state)
        fresh = reopened(data)
        self.assertEqual(record.restore(fresh, data), record.RESTORED)
        self.assertEqual(status(fresh), 'approved')
        self.assertEqual(len(doubted(fresh)), 1)

class RebindTests(unittest.TestCase):
    def test_new_work_id_keeps_finished_and_unfinished_reviews(self):
        for finished in (True, False):
            with self.subTest(finished=finished):
                state = work_state()
                epoch = finish_everything(state)
                if finished:
                    sr.commit(state, epoch)
                before = status(state)
                self.assertTrue(record.rebind(state, 'w2', new_book([], 'w2')))
                self.assertEqual(state['active_work_id'], 'w2')
                self.assertEqual(status(state), before)
                self.assertEqual(state[fr.STATE].epoch, epoch)
                if not finished:
                    self.assertEqual(sr.commit(state, epoch), (True, 'recorded'))

    def test_a_review_of_other_content_is_not_carried(self):
        state = approved_state()
        state['draft'] += ' 고침'
        self.assertFalse(record.rebind(state, 'w2', new_book([], 'w2')))
        self.assertEqual(status(state), 'hold')
        self.assertEqual(state[fr.STATE].reviews, {})

    def test_pending_topic_change_or_old_draft_keeps_nothing(self):
        for change in (dict(topic_pending='새 주제'), dict(topic_review=dict(draft_pending=True))):
            with self.subTest(change):
                state = dict(approved_state(), **change)
                self.assertIsNone(record.capture(state))
                self.assertFalse(record.rebind(state, 'w2', new_book([], 'w2')))


class SavedReviewScreenTests(SimplifyAppBase):
    """실제로 쓰는 무료 Gemini 모드 화면. 전송은 모두 막아 두고 0회인지 확인한다."""

    expected_posts = 0

    def setUp(self):
        super().setUp()
        self.post = self.enterContext(patch('gemini_operating.post_gemini'))
        self.addCleanup(lambda: self.assertEqual(self.post.call_count, self.expected_posts))

    def open(self, advanced=False):
        app = AppTest.from_string(app_source(self.root, routed=True, advanced=advanced), default_timeout=30)
        return app

    def written(self, *, advanced=False, **changes):
        app = self.open(advanced)
        state = dict(make_state(), **changes)
        state.pop('active_work_id')
        for key, value in state.items():
            app.session_state[key] = value
        app.run()
        self.assertFalse(app.exception)
        return app

    def click(self, app, label):
        next(b for b in app.button if b.label == label).click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error, [e.value for e in app.error])

    def go(self, app, page):
        app.sidebar.radio(key='workspace_page').set_value(page).run()
        self.assertFalse(app.exception)

    def judge(self, app, *, commit=True):
        """화면에서 누르는 판정을 같은 규칙 함수로 한 번에 채운다(17번 클릭 대신)."""
        keys = (*CONTENT_KEYS, fr.STATE, review_scope.STATE, HISTORY)
        state = {key: app.session_state[key] for key in keys if key in app.session_state}
        epoch = finish_everything(state)
        if commit:
            self.assertEqual(sr.commit(state, epoch), (True, 'recorded'))
        for key in (fr.STATE, review_scope.STATE, HISTORY, sr.STATE):
            if key in state:
                app.session_state[key] = state[key]
        app.run()
        self.assertFalse(app.exception)

    def assert_status(self, app, text):
        self.assertIn('최종 검수 상태: ' + text, [m.value for m in app.markdown])
        # 검수를 마친 화면에 '남은 확인'이 보이면 처음부터 다시 해야 하는 것으로 읽힌다.
        finished = text == '검수 완료'
        self.assertEqual(sr.APPROVED_GUIDE in [s.value for s in app.success], finished)
        if finished:
            self.assertFalse(any(c.value.startswith('남은 확인') for c in app.caption))

    def load(self, name):
        app = self.open().run()
        app.selectbox(key=next(w.key for w in app.selectbox if w.label == '불러오거나 저장할 작업 선택')).select(name).run()
        self.click(app, '불러오기')
        return app

    def files(self):
        return sorted((self.root / 'data').glob('blog_*.json'))

    def test_finished_review_is_saved_from_the_review_screen_and_reopened(self):
        app = self.written()
        self.go(app, 'final_simple')
        self.assertFalse(any(b.label == '검수까지 저장' for b in app.button))  # 아직 누른 판정이 없다
        self.judge(app)
        self.assert_status(app, '검수 완료')
        self.click(app, '게시용 원고 만들기')
        copy = app.session_state['publication_copy']['result']
        self.assert_status(app, '검수 완료')
        self.assertIn(copy.html, [c.value for c in app.code])
        # 판정은 누르는 대로 저장되므로 저장 버튼을 찾지 않아도 된다.
        self.assertFalse(any(b.label == '검수까지 저장' for b in app.button))
        path, = self.files()
        self.assertTrue(any('이 검수는 작업 파일에 저장되어 있습니다 · ' + path.name in c.value for c in app.caption))
        self.assertIn(record.KEY, read_work_json(path)['v0.2'])

        app = self.load(path.name)
        self.assertTrue(any('저장된 검수 기록도 함께 불러왔습니다' in s.value for s in app.success))
        self.assertTrue(any('**최종 사람 검수** 검수 완료' in m.value for m in app.markdown))
        self.assertTrue(any('저장 상태 · 저장됨' in c.value for c in app.caption))
        self.go(app, 'final_simple')
        self.assert_status(app, '검수 완료')
        self.assertFalse(next(b for b in app.button if b.label == '게시용 원고 만들기').disabled)

        # 원고를 한 글자라도 고치면 지금까지처럼 처음부터 검수한다.
        self.go(app, 'draft')
        field = next(t for t in app.text_area if t.label == '원고')
        field.set_value(field.value + ' ').run()
        self.go(app, 'final_simple')
        self.assert_status(app, '보류')

    def test_unfinished_review_continues_after_reopening_and_updates_the_same_file(self):
        app = self.written()
        self.judge(app, commit=False)
        self.click(app, '새 작업 저장')
        path, = self.files()
        app = self.load(path.name)
        self.go(app, 'final_simple')
        self.assert_status(app, '보류')
        self.click(app, '최종 검수 완료')
        self.assert_status(app, '검수 완료')
        self.assertEqual(self.files(), [path])
        app = self.load(path.name)
        self.go(app, 'final_simple')
        self.assert_status(app, '검수 완료')

    def test_mismatching_record_opens_the_file_with_a_notice_and_a_fresh_review(self):
        app = self.written()
        self.judge(app)
        self.click(app, '새 작업 저장')
        path, = self.files()
        data = json.loads(path.read_text(encoding='utf-8'))
        data['v0.2'][record.KEY]['content'] = '0' * 64
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        app = self.load(path.name)
        self.assertTrue(any('검수 기록은 지금 원고·자료와 맞지 않거나' in w.value for w in app.warning))
        self.assertEqual(app.session_state['draft'], data['원고'])
        self.go(app, 'final_simple')
        self.assert_status(app, '보류')

    def test_loading_keeps_evidence_links_and_local_warnings_in_the_free_mode(self):
        """앱이 자료를 기본 선택하는 것만으로 저장된 문장별 근거 연결이 지워지지 않는다."""
        app = self.written()
        links = app.session_state['evidence_candidates']['selections']
        self.assertEqual(len(links), 10)
        self.click(app, '새 작업 저장')
        app = self.load(self.files()[0].name)
        app.run()
        self.assertTrue(app.session_state['ai_generation_source_ids'])
        self.assertEqual(app.session_state['evidence_candidates']['selections'], links)
        self.assertIsNotNone(app.session_state['semantic_review'])
        self.go(app, 'draft')
        self.assertFalse(any('이전 자료를 바탕으로' in w.value for w in app.warning))
        # 사람이 생성 자료를 직접 바꾸면 기존 규칙대로 근거와 검수를 다시 받는다.
        chosen = next(w for w in app.multiselect if w.label == 'AI 원고 생성에 사용할 등록 자료')
        chosen.set_value(chosen.value[:1]).run()
        self.assertFalse(app.exception)
        self.assertIsNone(app.session_state['evidence_candidates'])

    def test_an_ai_doubt_keeps_waiting_for_a_person_after_saving_and_reopening(self):
        """독립 검토가 화면에서 재현한 순서: 모두 판정 → AI가 모순 의심 → 검수까지 저장 → 완료 버튼이 켜졌다."""
        app = self.written(advanced=True)
        self.judge(app, commit=False)
        self.go(app, 'facts')
        self.click(app, '4A 로컬 검토 실행')
        state = app.session_state

        def control(kind, key):
            return getattr(app, kind)(key=widget_key(state, key))

        epoch = state['semantic_epoch']
        control('radio', 'semantic_mode_' + epoch).set_value(gemini_operating.REVIEW_MODE).run()
        sentence_id, candidate_id = next(iter(state['evidence_candidates']['selections'].items()))
        control('multiselect', 'semantic_claims_' + epoch).set_value([sentence_id]).run()
        control('multiselect', f'semantic_candidates_{epoch}_{sentence_id}').set_value([candidate_id]).run()
        self.click(app, '실제 전송 미리보기 생성')
        self.expected_posts = 1
        self.post.return_value = gemini_response(response_data(state['semantic_preview'], 'contradicts_in_context'))
        control('checkbox', 'semantic_consent_' + state['semantic_consent_epoch']).check().run()
        self.click(app, 'AI 의미 대조 실행')

        def assert_waiting(app):
            self.go(app, 'final_simple')
            self.assertIn('남은 확인 · ② 문장 대조 1건, ② 자료 간 상충 확인', [c.value for c in app.caption])
            self.assertEqual(len([e for e in app.error if 'AI 비교 의견 · 모순 의심' in e.value]), 1)
            self.assertTrue(next(b for b in app.button if b.label == '최종 검수 완료').disabled)

        assert_waiting(app)
        self.go(app, 'home')
        self.click(app, '새 작업 저장')
        self.click(app, '새 작업 저장')  # 두 번째부터는 작업 ID가 다른 사본
        self.assertIsNone(app.session_state.get('semantic_result'))  # AI 결과 자체는 새 작업 ID로 넘어가지 않는다
        assert_waiting(app)
        self.assertEqual(len(self.files()), 2)
        for path in self.files():
            assert_waiting(self.load(path.name))

    def test_a_review_stopped_by_an_ai_failure_says_that_it_is_not_saved(self):
        app = self.written()
        self.judge(app)
        app.session_state['semantic_failure'] = fr.SemanticFailure(
            fr.review_revision(app.session_state), app.session_state['semantic_epoch'], 'result', 'event')
        self.go(app, 'final_simple')
        self.assert_status(app, '보류')

        def told():
            return any('작업 파일에 저장되지 않습니다' in w.value for w in app.warning)

        self.assertTrue(told())
        self.assertFalse(any(b.label == '검수까지 저장' for b in app.button))
        self.go(app, 'home')
        self.assertFalse(told())
        self.click(app, '새 작업 저장')
        self.assertTrue(told())
        self.assertNotIn(record.KEY, read_work_json(self.files()[0])['v0.2'])

    def test_the_review_screen_offers_its_save_button_while_autosave_fails(self):
        with patch('work_autosave.store', side_effect=OSError('가상 디스크 오류')):
            app = self.written()
            self.judge(app)
            self.go(app, 'final_simple')
            self.assertTrue(any('자동 저장을 못 하고 있습니다: 가상 디스크 오류' in e.value for e in app.error))
            self.assertTrue(any('아직 파일에 저장되지 않았습니다' in i.value for i in app.info))
            self.click(app, '검수까지 저장')
            self.assert_status(app, '검수 완료')
        path, = self.files()
        self.assertIn(record.KEY, read_work_json(path)['v0.2'])

    def copies(self, path):
        return sorted((self.root / 'data/private/autosave-previous' / path.stem).glob('*.json'))

    def test_an_unfinished_review_survives_the_app_just_closing(self):
        app = self.written()
        self.judge(app, commit=False)
        later = self.open().run()
        self.click(later, '이어서 하기')
        self.go(later, 'final_simple')
        self.assert_status(later, '보류')
        self.click(later, '최종 검수 완료')
        self.assert_status(later, '검수 완료')

    def test_a_review_dropped_by_a_cancelled_topic_change_can_be_brought_back(self):
        app = self.written()
        self.judge(app)
        path, = self.files()
        reviewed = path.read_bytes()
        next(w for w in app.text_input if w.label == '블로그 주제').set_value('잘못 친 주제').run()
        self.assertEqual(path.read_bytes(), reviewed)
        self.click(app, '변경 취소')
        self.assertNotIn(record.KEY, read_work_json(path)['v0.2'])  # the file follows the screen: review again
        self.assertEqual([copy.read_bytes() for copy in self.copies(path)], [reviewed])
        self.click(app, '이전 상태로 되돌리기')
        self.go(app, 'final_simple')
        self.assert_status(app, '검수 완료')

    def test_starting_another_topic_leaves_the_finished_review_in_its_file(self):
        app = self.written()
        self.judge(app)
        path, = self.files()
        reviewed = path.read_bytes()
        next(w for w in app.text_input if w.label == '블로그 주제').set_value('다음 글의 주제').run()
        self.click(app, '기존 작업 저장 후 새 작업 시작')
        self.assertEqual(path.read_bytes(), reviewed)
        self.assertEqual(len(self.files()), 2)
        app = self.load(path.name)
        self.go(app, 'final_simple')
        self.assert_status(app, '검수 완료')

    def test_an_ai_failure_takes_the_review_out_of_the_file_and_keeps_a_copy(self):
        app = self.written()
        self.judge(app)
        path, = self.files()
        reviewed = path.read_bytes()
        app.session_state['semantic_failure'] = fr.SemanticFailure(
            fr.review_revision(app.session_state), app.session_state['semantic_epoch'], 'result', 'event')
        app.run()
        self.assertNotIn(record.KEY, read_work_json(path)['v0.2'])
        self.assertEqual([copy.read_bytes() for copy in self.copies(path)], [reviewed])

    def test_automatic_recovery_copies_never_hold_the_review(self):
        without_file_autosave(self)
        app = self.written()
        self.judge(app)
        app.run()
        copies = list((self.root / 'data' / 'private' / 'recovery').glob('*.json'))
        self.assertTrue(copies)
        for path in copies:
            self.assertNotIn(record.KEY, path.read_text(encoding='utf-8'))
            self.assertIsNotNone(RecoveryStore(self.root).load(path.stem))


if __name__ == '__main__':
    unittest.main()
