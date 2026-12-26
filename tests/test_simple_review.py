"""간편 최종 검수(simple_review) 오프라인 테스트. 외부 호출 없음."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
import final_review as fr
import simple_review as sr
from review_comparison import selected_pairs
from review_scope import commentary_candidates, confirm_commentary
from case_evidence import auto_link
from evidence_candidates import CURRENT_METHOD, build_candidates, spans
from manual_sources import make_source
from test_simplify_2d import make_state


def start(state):
    session = fr.synchronize(state)
    return session.epoch


def finish_everything(state, outcome=sr.MATCH, fix_number=None):
    """사람이 화면에서 누르는 순서 그대로 모든 판정을 채운다."""
    eligible = commentary_candidates(state, spans(state['draft']))
    if eligible:
        confirm_commentary(state, [s for s, _ in eligible])
    epoch = start(state)
    for source in state['manual_sources']:
        assert sr.set_source(state, epoch, source['source_id'], True)
    issues = issues_of(state)
    for row in sr.fact_rows(state, issues):
        verdict = sr.FIX if row['number'] == fix_number else outcome
        assert sr.set_row(state, epoch, row['sentence']['sentence_id'], sr.default_option(row), verdict)
    assert sr.set_conflicts(state, epoch, sr.NO_CONFLICT)
    for item in ('privacy', 'draft'):
        assert sr.set_check(state, epoch, item, True)
    return epoch


def issues_of(state):
    """화면이 쓰는 것과 같은 앱 의심 사항(final_review.refresh_view의 coverage[3])."""
    return fr.refresh_view(state)[3][3]


def status(state):
    return fr.refresh_view(state)[4]


def ai_answers(state, outcome, *, about='63%', relation=None):
    """AI 의미 대조가 `about`이 든 문장과 앱이 연결한 근거에 outcome으로 답한 상태(외부 호출 없음). 화면도 한 번 그린다."""
    sentence, candidate = next(pair for pair in selected_pairs(state)[0] if about in pair[0]['text'])
    ids = dict(sentence_id=sentence['sentence_id'])
    state['semantic_result'] = dict(ai_result=dict(
        assessments=[dict(ids, candidate_id=candidate['candidate_id'], outcome=outcome)],
        source_relations=[dict(ids, left_candidate_id='a', right_candidate_id='b', content_relation=relation)]
        if relation else []))
    left(state)


def left(state):
    """간편 화면의 '남은 확인' 목록."""
    view = fr.refresh_view(state, None, state.get('semantic_result'))
    return sr.progress(state, view[0], view[3][3])[0]


def doubted(state):
    """AI 의심이 함께 보이는 문장."""
    issues = fr.refresh_view(state, None, state.get('semantic_result'))[3][3]
    return [row for row in sr.fact_rows(state, issues) if any('AI 비교 의견' in text for text in row['findings'])]


def judge_doubted(state):
    """AI 의심을 화면에서 보고 그 문장과 자료 간 상충을 판정한다."""
    epoch, meaning = start(state), state.get('semantic_result')
    for row in doubted(state):
        assert sr.set_row(state, epoch, row['sentence']['sentence_id'], sr.default_option(row), sr.MATCH, None, meaning)
    assert sr.set_conflicts(state, epoch, sr.NO_CONFLICT, None, meaning)


class SimpleReviewLogicTests(unittest.TestCase):
    def test_rows_cover_in_scope_sentences_with_full_source_option(self):
        state = make_state()
        start(state)
        rows = sr.fact_rows(state)
        self.assertTrue(rows)
        eligible = {s for s, _ in commentary_candidates(state, spans(state['draft']))}
        for row in rows:
            self.assertNotIn(row['sentence']['start'], eligible)
            kinds = [option[3] for option in row['options']]
            self.assertEqual(kinds.count('full'), len(state['manual_sources']))
            if row['selected']:
                self.assertEqual(row['options'][0][0], row['selected'])

    def test_nothing_passes_without_clicks(self):
        state = make_state()
        epoch = start(state)
        ok, message = sr.commit(state, epoch)
        self.assertFalse(ok)
        self.assertIn('① 출처 확인', message)
        self.assertIn('② 문장 대조', message)
        self.assertEqual(status(state), 'hold')
        self.assertEqual(fr.synchronize(state).reviews, {})

    def test_all_match_records_existing_format_and_approves(self):
        state = make_state()
        selections = deepcopy(state['evidence_candidates']['selections'])
        epoch = finish_everything(state)
        self.assertEqual(sr.commit(state, epoch), (True, 'recorded'))
        reviews = fr.synchronize(state).reviews
        for item in fr.EVIDENCE_ITEMS:
            self.assertEqual(reviews[item].outcome, 'manual')
            self.assertTrue(reviews[item].basis.startswith('간편 검수'))
            self.assertLessEqual(len(reviews[item].basis), sr.MAX_BASIS)
        self.assertEqual(reviews['privacy'].outcome, 'confirmed')
        self.assertEqual(reviews['draft'].outcome, 'confirmed')
        self.assertEqual(status(state), 'approved')
        self.assertEqual(state['evidence_candidates']['selections'], selections)  # 근거 선택은 바꾸지 않음
        self.assertNotIn(sr.STATE, state)

    def test_one_fix_rejects_with_sentence_in_basis(self):
        state = make_state()
        epoch = finish_everything(state, fix_number=None)
        target = sr.fact_rows(state)[0]
        sr.set_row(state, epoch, target['sentence']['sentence_id'], sr.default_option(target), sr.FIX)
        self.assertEqual(sr.commit(state, epoch), (True, 'rejected'))
        reviews = fr.synchronize(state).reviews
        self.assertEqual(reviews['source'].outcome, 'issue')
        self.assertIn(f'문장 {target["number"]}: 수정 필요', reviews['source'].basis)
        self.assertEqual(status(state), 'rejected')

    def test_conflict_rejects(self):
        state = make_state()
        epoch = finish_everything(state)
        sr.set_conflicts(state, epoch, sr.CONFLICT)
        self.assertEqual(sr.commit(state, epoch), (True, 'rejected'))
        self.assertEqual(fr.synchronize(state).reviews['conflicts'].outcome, 'issue')

    def test_draft_change_invalidates_clicks(self):
        state = make_state()
        epoch = finish_everything(state)
        state['draft'] = state['draft'] + '\n추가 문장입니다.'
        ok, _ = sr.commit(state, epoch)
        self.assertFalse(ok)
        new_epoch = start(state)
        self.assertNotEqual(new_epoch, epoch)
        self.assertFalse(sr.set_source(state, epoch, state['manual_sources'][0]['source_id'], True))

    def test_option_must_belong_to_the_row(self):
        state = make_state()
        epoch = start(state)
        first, second = sr.fact_rows(state)[:2]
        foreign = next(o[0] for o in second['options'] if o[3] != 'full')
        if foreign not in {o[0] for o in first['options']}:
            self.assertFalse(sr.set_row(state, epoch, first['sentence']['sentence_id'], foreign, sr.MATCH))
        self.assertFalse(sr.set_row(state, epoch, first['sentence']['sentence_id'], 'full:nope', sr.MATCH))
        self.assertFalse(sr.set_row(state, epoch, first['sentence']['sentence_id'],
                                    sr.default_option(first), 'approved'))

    def test_changing_option_clears_verdict(self):
        state = make_state()
        epoch = start(state)
        row = sr.fact_rows(state)[0]
        sid = row['sentence']['sentence_id']
        sr.set_row(state, epoch, sid, sr.default_option(row), sr.MATCH)
        sr.clear_row(state, epoch, sid)
        self.assertNotIn(sid, state[sr.STATE]['rows'])

    def test_existing_issue_record_blocks_completion(self):
        state = make_state()
        epoch = finish_everything(state)
        self.assertTrue(fr.apply_action(state, epoch, 'numbers', 'issue', '고급 화면에서 기록한 오류'))
        ok, message = sr.commit(state, epoch)
        self.assertFalse(ok)
        self.assertIn('기존 오류 기록 철회 필요', message)

    def test_stale_candidates_block(self):
        state = make_state()
        state['evidence_candidates'] = dict(state['evidence_candidates'], method='lexical_v5')
        start(state)
        self.assertIsNone(sr.fact_rows(state))

    def test_review_candidate_offered_but_never_selected(self):
        state = make_state()
        start(state)
        book = state['evidence_candidates']
        for row in sr.fact_rows(state):
            for option in row['options']:
                if option[3] == 'review':
                    self.assertNotIn(option[0], book['selections'].values())

    def test_ai_failure_blocks_until_independent_manual_record(self):
        state = make_state()
        epoch = start(state)
        self.assertTrue(fr.apply_action(state, epoch, 'numbers', 'failed'))
        epoch = finish_everything(state)
        ok, message = sr.commit(state, epoch)
        self.assertFalse(ok)
        self.assertIn('AI 검토 실패 항목 직접 검토 필요', message)
        self.assertEqual(status(state), 'hold')
        # 고급 화면에서 사람이 쓴 독립 검토 기록이 있으면 완료할 수 있고, 그 기록은 덮어쓰지 않는다.
        self.assertTrue(fr.apply_action(state, epoch, 'numbers', 'manual', '고급 화면 직접 대조 기록'))
        self.assertEqual(sr.commit(state, epoch), (True, 'recorded'))
        self.assertEqual(fr.synchronize(state).reviews['numbers'].basis, '고급 화면 직접 대조 기록')
        self.assertEqual(status(state), 'approved')

    def _flag_numbers(self, state):
        """앱이 고른 근거에 수치 불일치 의심을 넣는다(numeric_review). 근거 선택은 바꾸지 않는다."""
        book = state['evidence_candidates']
        sentence = next(s for s in book['sentences'] if book['selections'].get(s['sentence_id']))
        candidate = next(c for c in sentence['candidates']
                         if c['candidate_id'] == book['selections'][sentence['sentence_id']])
        candidate['numeric_review'] = {'differences': [{'kind': 'amount', 'claim': ['30만 원'],
                                                        'source': ['50만 원']}]}
        return sentence['sentence_id']

    def test_app_findings_shown_per_row_and_recorded_with_verdict(self):
        state = make_state()
        start(state)
        sid = self._flag_numbers(state)
        row = next(r for r in sr.fact_rows(state, issues_of(state)) if r['sentence']['sentence_id'] == sid)
        self.assertTrue(any('금액·수치' in text and '50만 원' in text for text in row['findings']))
        epoch = finish_everything(state)
        self.assertEqual(sr.commit(state, epoch), (True, 'recorded'))
        reviews = fr.synchronize(state).reviews
        self.assertIn('앱 경고가 있던 문장 1건 포함', reviews['source'].basis)
        self.assertIn(f'문장 {row["number"]}: 일치 (앱 경고 1건 확인 후 판정)', reviews['source'].basis)

    def test_verdict_before_new_app_finding_is_invalidated(self):
        state = make_state()
        epoch = finish_everything(state)  # 의심 사항이 없을 때 판정
        sid = self._flag_numbers(state)  # 이후 앱이 의심 사항을 새로 감지
        ok, message = sr.commit(state, epoch)
        self.assertFalse(ok)
        self.assertIn('② 문장 대조 1건', message)
        self.assertEqual(status(state), 'hold')
        row = next(r for r in sr.fact_rows(state, issues_of(state)) if r['sentence']['sentence_id'] == sid)
        self.assertTrue(sr.set_row(state, epoch, sid, sr.default_option(row), sr.MATCH))
        self.assertEqual(sr.commit(state, epoch), (True, 'recorded'))


    def test_ai_result_changed_after_render_blocks_clicks(self):
        """화면이 쓴 AI 검토 결과가 지금과 다르면 판정·완료를 받지 않는다(화면이 넘긴 경고를 믿지 않음)."""
        state = make_state()
        epoch = finish_everything(state)
        row = sr.fact_rows(state, issues_of(state))[0]
        stale = {'sentences': []}  # 화면을 그릴 때의 (지금과 다른) 로컬 검토 결과
        self.assertFalse(sr.set_row(state, epoch, row['sentence']['sentence_id'], sr.default_option(row),
                                    sr.MATCH, stale, None))
        ok, message = sr.commit(state, epoch, stale, None)
        self.assertFalse(ok)
        self.assertIn('AI 검토 결과가 바뀌었습니다', message)
        self.assertEqual(status(state), 'hold')

    def test_same_finding_across_items_counts_once(self):
        text = '문장입니다.'
        finding = fr.ComparisonFinding('AI 비교 의견 · 모순 의심', text)
        other = fr.ComparisonFinding('다른 문장 의견', '다른 문장.')
        issues = {item: [finding, other] for item in fr.EVIDENCE_ITEMS}
        found = sr.row_findings(text, issues)
        self.assertEqual(len(found), 1)
        self.assertIn('AI 비교 의견 · 모순 의심', found[0])
        for item in ('source', 'numbers', 'dates', 'scope'):
            self.assertIn(fr.ITEMS[item], found[0])

    def test_every_ai_opinion_reaches_a_sentence_without_numbers_or_conditions(self):
        """비교할 숫자·날짜·조건이 없는 문장에 '조건 누락 의심'이 와도 검수 화면이 멈추지 않는다."""
        sentence = dict(sentence_id='s', text='행정안전부는 현장의 불편을 직접 해결하는 방식을 소개했습니다.')
        candidate = dict(candidate_id='c', excerpt='현장의 불편을 직접 해결', title='자료')
        for outcome, label in fr.AI_LABELS.items():
            with self.subTest(outcome):
                issues = fr.comparison_issues([(sentence, candidate)], None, {('s', ('c',)): outcome}, {('s', 'c')})
                found = sr.row_findings(sentence['text'], issues)
                self.assertEqual([label in text for text in found], [] if outcome == 'supports_in_context' else [True])

    def test_a_judgment_made_before_an_ai_doubt_has_to_be_made_again(self):
        for relation, waiting in ((None, ['② 문장 대조 1건', '② 자료 간 상충 확인']),
                                  ('potential_conflict', ['② 자료 간 상충 확인'])):
            with self.subTest(relation=relation):
                state = make_state()
                epoch = finish_everything(state)
                self.assertEqual(left(state), [])
                ai_answers(state, 'supports_in_context' if relation else 'contradicts_in_context', relation=relation)
                self.assertEqual(left(state), waiting)
                self.assertFalse(sr.commit(state, epoch, None, state['semantic_result'])[0])
                judge_doubted(state)
                self.assertEqual(sr.commit(state, epoch, None, state['semantic_result']), (True, 'recorded'))

    def test_an_ai_doubt_leaves_only_with_a_newer_opinion_on_the_same_evidence(self):
        """AI 결과 자체는 다음 요청을 준비하기만 해도 사라진다. 의심까지 사라지면 그 전에 누른 '일치'가 되살아난다."""
        state = make_state()
        finish_everything(state)
        ai_answers(state, 'contradicts_in_context')
        waiting = left(state)
        state.pop('semantic_result')
        self.assertEqual(left(state), waiting)
        ai_answers(state, 'supports_in_context', about='만족도 조사')  # 다른 문장에 대한 새 의견
        self.assertEqual(left(state), waiting)
        ai_answers(state, 'supports_in_context')
        self.assertEqual(left(state), [])
        state.pop('semantic_result')
        self.assertEqual(left(state), [])

    def test_a_doubt_raised_before_the_evidence_is_linked_again_is_kept(self):
        """3단계에서 원고를 고치고 AI 의미 대조부터 하면 그때는 근거 묶음이 없다. 4단계에서 다시 연결하면 보여야 한다."""
        state = make_state()
        ai_answers(state, 'supports_in_context')
        state['semantic_result']['ai_result']['assessments'][0]['outcome'] = 'contradicts_in_context'
        book = state.pop('evidence_candidates')
        state['semantic_review'] = dict(sentences=book['sentences'])
        fr.refresh_view(state, None, state['semantic_result'])
        del state['semantic_result'], state['semantic_review']
        state['evidence_candidates'] = book
        self.assertEqual(['63%' in row['sentence']['text'] for row in doubted(state)], [True])

    def test_a_doubt_wins_when_one_answer_disagrees_on_two_identical_sentences(self):
        rows = [dict(sentence_id=sid, text='같은 문장입니다.') for sid in ('s1', 's2')]
        for outcomes in (('contradicts_in_context', 'supports_in_context'),
                         ('supports_in_context', 'contradicts_in_context')):
            with self.subTest(outcomes):
                state = dict(evidence_candidates=dict(sentences=rows))
                fr.remember_doubts(state, dict(ai_result=dict(source_relations=[], assessments=[
                    dict(sentence_id=row['sentence_id'], candidate_id='c', outcome=outcome)
                    for row, outcome in zip(rows, outcomes)])))
                self.assertEqual(state[fr.DOUBTS], {('같은 문장입니다.', ('c',)): 'contradicts_in_context'})

    def test_a_doubt_about_a_passage_the_app_did_not_choose_is_shown(self):
        """날짜가 든 문장은 로컬 검토가 AI에 앱이 고르지 않은 구절을 보낼 수 있다. 그 의심도 4단계에 보여야 한다."""
        for linked, outcome, shown in ((True, 'contradicts_in_context', True), (True, 'omits_qualifications', True),
                                       (True, 'insufficient_evidence', False),
                                       (False, 'insufficient_evidence', True), (False, 'supports_in_context', False)):
            with self.subTest(linked=linked, outcome=outcome):
                state = make_state()
                sid = next(s['sentence_id'] for s, _ in selected_pairs(state)[0] if '89%' in s['text'])
                if not linked:
                    del state['evidence_candidates']['selections'][sid]
                finish_everything(state)
                self.assertEqual(left(state), [])
                state['semantic_result'] = dict(ai_result=dict(source_relations=[], assessments=[
                    dict(sentence_id=sid, candidate_id='앱이 고르지 않은 구절', outcome=outcome)]))
                self.assertEqual(left(state), ['② 문장 대조 1건'] if shown else [])
                self.assertEqual(['89%' in row['sentence']['text'] for row in doubted(state)], [True] * shown)

    def test_the_same_doubt_about_another_passage_is_a_new_question(self):
        """독립 검토 재현: 두 번째 '모순 의심'의 문구가 첫 번째와 같아서 앞서 누른 '일치'가 그대로 유효했다."""
        state = make_state()
        finish_everything(state)
        row = next(r for r in state['evidence_candidates']['sentences'] if '89%' in r['text'])
        for passage in row['review_candidates'][:2]:
            state['semantic_result'] = dict(ai_result=dict(source_relations=[], assessments=[
                dict(sentence_id=row['sentence_id'], candidate_id=passage['candidate_id'],
                     outcome='contradicts_in_context')]))
            self.assertEqual(left(state), ['② 문장 대조 1건'])
            self.assertIn(' '.join(passage['excerpt'].split()), ' '.join(doubted(state)[0]['findings']))
            judge_doubted(state)
            self.assertEqual(left(state), [])

    def test_a_doubted_sentence_is_never_set_aside_as_commentary(self):
        """독립 검토 재현: 숫자·인용이 없는 문장은 AI가 모순을 의심해도 '해설로 확인'만 누르면 검수가 끝났다."""
        for confirmed in (False, True):
            with self.subTest(confirmed_before_the_doubt=confirmed):
                state = make_state()
                eligible = commentary_candidates(state, spans(state['draft']))
                target, text = eligible[0]
                if confirmed:
                    finish_everything(state)
                    self.assertEqual((left(state), sr.explained_count(state)), ([], len(eligible)))
                row = next(r for r in state['evidence_candidates']['sentences'] if r['start'] == target)
                state['semantic_result'] = dict(ai_result=dict(source_relations=[], assessments=[
                    dict(sentence_id=row['sentence_id'], candidate_id='구절', outcome='contradicts_in_context')]))
                left(state)
                self.assertEqual([r['sentence']['text'] for r in doubted(state)], [text])
                self.assertNotIn(target, [start for start, _ in commentary_candidates(state, spans(state['draft']))])
                self.assertEqual(sr.explained_count(state), len(eligible) - 1 if confirmed else 0)
                if confirmed:
                    self.assertEqual(left(state), ['② 문장 대조 1건'])
                    judge_doubted(state)
                    self.assertEqual(left(state), [])

    def test_a_conflict_reported_on_another_sentence_is_a_new_question(self):
        state = make_state()
        finish_everything(state)
        for about in ('63%', '만족도 조사'):
            ai_answers(state, 'supports_in_context', about=about, relation='potential_conflict')
            self.assertEqual(left(state), ['② 자료 간 상충 확인'])
            judge_doubted(state)
            self.assertEqual(left(state), [])


class SimpleReviewPageTests(unittest.TestCase):
    def test_app_warnings_are_never_folded_away(self):
        """설명과 낱말 목록은 접어도, 판정 전에 봐야 하는 앱 의심 사항과 값 차이 경고는 펼쳐져 있어야 한다."""
        state = make_state()
        SimpleReviewLogicTests._flag_numbers(None, state)
        with TemporaryDirectory() as root, patch.object(
                sr, 'compare_claim', return_value=('different_values', [('금액', '30만 원', '50만 원')])):
            app = AppTest.from_string(app_source(Path(root), routed=True), default_timeout=30)
            for key, value in deepcopy(state).items():
                app.session_state[key] = value
            app.run()
            app.sidebar.radio(key='workspace_page').set_value('final_simple').run()
            self.assertFalse(app.exception)
            for boxes, text in ((lambda area: area.error, '앱이 감지한 의심 사항 1건'),
                                (lambda area: area.warning, '앱이 값 차이를 감지했습니다')):
                self.assertTrue([e for e in boxes(app) if text in e.value], text)
                self.assertFalse([e for box in app.expander for e in boxes(box) if text in e.value], text)

    def test_page_renders_and_finish_is_disabled_until_judged(self):
        with TemporaryDirectory() as root, patch('gemini_operating.post_gemini') as post:
            # 기본 3초는 전체 앱 첫 실행(모듈 로드)에 빠듯해 부하에 따라 시간 초과가 났다(수정 전 코드도 3회 중 2회).
            app = AppTest.from_string(app_source(Path(root), routed=True), default_timeout=30)
            for key, value in make_state().items():
                app.session_state[key] = value
            app.run()
            app.sidebar.radio(key='workspace_page').set_value('final_simple').run()
            self.assertFalse(app.exception)
            finish = next(b for b in app.button if b.label == '최종 검수 완료')
            self.assertTrue(finish.disabled)
            labels = [b.label for b in app.button]
            self.assertIn('일치', labels)
            self.assertIn('수정 필요', labels)
            next(b for b in app.button if b.label == '일치').click().run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.session_state[sr.STATE]['rows']), 1)
            post.assert_not_called()

    def test_a_passage_from_the_web_is_shown_as_plain_text_in_the_warning(self):
        """의심 문구에는 수집한 원문 구절이 들어간다. 그 안의 기호가 화면에서 그림이나 링크로 바뀌면 안 된다."""
        picture = '![안내](https://www.example.org/a.png)'
        source = make_source('가상 조사', '가상 기관', url='https://www.example.org/1', published_at='2026-12-01',
                             text='이용자의 89%가 만족한다고 답했습니다.\n' + picture + ' 이용자의 만족 비율은 98%입니다.')
        draft = f'이용자의 89%가 만족한다고 답했습니다 [자료 ID: {source["source_id"]}].'
        state = dict(draft=draft, draft_title='가상 조사 안내', topic='가상 조사', references='', active_work_id='w1',
                     manual_sources=[source], evidence_candidates=auto_link(
                         build_candidates(draft, [source], '가상 조사 안내', method=CURRENT_METHOD)))
        row, = state['evidence_candidates']['sentences']
        passage = next(c for c in (*row['candidates'], *row['review_candidates']) if picture in c['excerpt'])
        state[fr.DOUBTS] = {(row['text'], (passage['candidate_id'],)): 'contradicts_in_context'}
        with TemporaryDirectory() as root:
            app = AppTest.from_string(app_source(Path(root), routed=True), default_timeout=30)
            for key, value in state.items():
                app.session_state[key] = value
            app.run()
            app.sidebar.radio(key='workspace_page').set_value('final_simple').run()
            self.assertFalse(app.exception)
            shown, = [box.value for box in app.error if '모순 의심' in box.value]
            self.assertIn('98%', shown)
            self.assertNotIn(picture, shown)


if __name__ == '__main__':
    unittest.main()
