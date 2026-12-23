"""4단계(간편 검수) 화면에서 문장 바로 고치기. 외부 호출 없음(소켓 차단 실행기·Mock)."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from case_evidence import auto_link
from draft_revisions import edit_sentence
from evidence_candidates import CURRENT_METHOD, build_candidates, context_revision, validate_book
import final_review as fr
import inline_edit
import simple_review as sr
from review_scope import commentary_candidates, synchronize_scope, sentence_scope
from evidence_candidates import spans
from test_simple_review import ai_answers, doubted, finish_everything, issues_of, judge_doubted, status
from test_simplify_2d import make_state

MARK = '[자료 ID: c0bc083b-0ffe-4b41-9503-99dee9f524c9]'


class MarkerTests(unittest.TestCase):
    def test_tail_marker_is_hidden_and_put_back_before_the_period(self):
        original = '공무원이 직접 만든 서비스입니다 ' + MARK + '.'
        shown, marks = inline_edit.editable(original)
        self.assertEqual(shown, '공무원이 직접 만든 서비스입니다.')
        self.assertEqual(marks, (MARK,))
        self.assertEqual(inline_edit.rebuild(original, '공무원이 만든 서비스입니다.'),
                         '공무원이 만든 서비스입니다 ' + MARK + '.')
        self.assertEqual(inline_edit.rebuild(original, '공무원이 만든 서비스'),
                         '공무원이 만든 서비스 ' + MARK)

    def test_several_tail_markers_stay_together(self):
        two = MARK + '[자료 ID: other]'
        original = '두 자료가 같은 내용을 말합니다 ' + two + '.'
        self.assertEqual(inline_edit.rebuild(original, '두 자료가 같은 내용입니다.'),
                         '두 자료가 같은 내용입니다 ' + two + '.')

    def test_rejects_typed_marker_empty_and_newline(self):
        original = '서비스입니다 ' + MARK + '.'
        for typed, message in ((MARK + ' 서비스입니다.', inline_edit.NO_MARKER_TYPING), ('  ', inline_edit.EMPTY),
                               ('첫 줄입니다.\n둘째 줄입니다.', inline_edit.NO_NEWLINE)):
            with self.assertRaises(ValueError) as caught:
                inline_edit.rebuild(original, typed)
            self.assertEqual(str(caught.exception), message)

    def test_middle_marker_must_stay_unchanged(self):
        original = '앞 내용 ' + MARK + ' 뒤 내용입니다.'
        shown, marks = inline_edit.editable(original)
        self.assertEqual(shown, original)
        self.assertEqual(marks, (MARK,))
        self.assertEqual(inline_edit.rebuild(original, '앞 ' + MARK + ' 뒤입니다.'), '앞 ' + MARK + ' 뒤입니다.')
        with self.assertRaises(ValueError):
            inline_edit.rebuild(original, '앞 내용 뒤 내용입니다.')

    def test_sentence_without_marker_is_plain(self):
        self.assertEqual(inline_edit.editable('해설 문장입니다.'), ('해설 문장입니다.', ()))
        self.assertEqual(inline_edit.rebuild('해설 문장입니다.', '고친 해설입니다.'), '고친 해설입니다.')


def edit_like_app(state, number, typed_suffix=' 고쳤습니다.'):
    """app.apply_inline_edit와 같은 순서(외부 호출 없는 부분)로 문장 하나를 고친다. (고친 문장 ID, 이어받은 수)."""
    session = fr.synchronize(state)
    scope = synchronize_scope(state)
    previous = state.get(sr.STATE) if state.get(sr.STATE, {}).get('epoch') == session.epoch else None
    book = state['evidence_candidates']
    sentence = book['sentences'][number - 1]
    shown, _ = inline_edit.editable(sentence['text'])
    replacement = inline_edit.rebuild(sentence['text'], shown.rstrip('.') + typed_suffix)
    after, entry = edit_sentence(state['draft'], sentence, replacement, book['context_revision'],
                                 book['selections'].get(sentence['sentence_id'], ''))
    state['draft'] = after
    state['draft_revision_history'] = state.get('draft_revision_history', []) + [entry]
    fresh = build_candidates(after, state['manual_sources'], state['draft_title'], method=CURRENT_METHOD)
    state['evidence_candidates'] = auto_link(inline_edit.carry_selections(book, fresh, {sentence['sentence_id']}))
    state['candidate_widget_epoch'] = 'after-edit'
    return sentence['sentence_id'], sr.carry_over(state, book, previous, {sentence['sentence_id']}, scope)


class CarryOverTests(unittest.TestCase):
    """B안: 한 문장을 고쳐도 바뀌지 않은 문장의 판정은 조건을 따져 이어받는다."""

    def setUp(self):
        self.state = make_state()
        self.epoch = finish_everything(self.state)
        self.before = {row['sentence']['text']: row for row in sr.fact_rows(self.state, issues_of(self.state))}
        self.target = sr.fact_rows(self.state)[0]['number']

    def test_selections_follow_unchanged_sentences_and_book_stays_valid(self):
        old = self.state['evidence_candidates']
        old_choice = {s['text']: old['selections'].get(s['sentence_id']) for s in old['sentences']}
        edited, _ = edit_like_app(self.state, self.target)
        book = self.state['evidence_candidates']
        validate_book(book, self.state['draft'], self.state['manual_sources'], self.state['draft_title'])
        for sentence in book['sentences']:
            if sentence['text'] in old_choice and sentence['sentence_id'] != edited:
                self.assertEqual(book['selections'].get(sentence['sentence_id']), old_choice[sentence['text']])

    def test_only_far_unchanged_verdicts_carry_and_the_rest_must_be_judged_again(self):
        old = self.state['evidence_candidates']['sentences']
        edited, carried = edit_like_app(self.state, self.target)
        near = {index + 1 for index in inline_edit.recheck_indices(old, {edited})}
        expected = [row for row in self.before.values() if row['number'] not in near]
        self.assertEqual(carried, len(expected))
        self.assertTrue(carried)
        session = fr.synchronize(self.state)
        self.assertNotEqual(session.epoch, self.epoch)  # 검수 세션은 새로 시작
        todo, _, judged = sr.progress(self.state, session, issues_of(self.state))
        rows = sr.fact_rows(self.state, issues_of(self.state))
        self.assertEqual(len(judged), carried)
        self.assertIn(f'② 문장 대조 {len(rows) - carried}건', todo)
        self.assertIn('② 자료 간 상충 확인', todo)
        self.assertIn('③ ' + fr.ITEMS['privacy'] + ' 확인', todo)
        self.assertIn('③ ' + fr.ITEMS['draft'] + ' 확인', todo)
        self.assertFalse(any(t.startswith('① 출처 확인') for t in todo))  # 자료가 그대로라 이어받음
        for row in rows:
            self.assertEqual(row['sentence']['sentence_id'] in judged, row['number'] not in near)
        ok, message = sr.commit(self.state, session.epoch)
        self.assertFalse(ok)  # 남은 확인 없이 통과하지 않음
        self.assertEqual(status(self.state), 'hold')

    def test_finishing_after_carry_records_carried_count(self):
        _, carried = edit_like_app(self.state, 8)  # 이어받은 3~6번 줄이 기록 앞부분(500자 이내)에 오게
        epoch = fr.synchronize(self.state).epoch
        data = self.state[sr.STATE]
        for row in sr.fact_rows(self.state, issues_of(self.state)):
            if row['sentence']['sentence_id'] not in data['rows']:
                self.assertTrue(sr.set_row(self.state, epoch, row['sentence']['sentence_id'], sr.default_option(row),
                                           sr.MATCH))
        self.assertTrue(sr.set_conflicts(self.state, epoch, sr.NO_CONFLICT))
        for item in ('privacy', 'draft'):
            self.assertTrue(sr.set_check(self.state, epoch, item, True))
        self.assertEqual(sr.commit(self.state, epoch), (True, 'recorded'))
        basis = fr.synchronize(self.state).reviews['source'].basis
        self.assertIn(f'문장 수정 전 판정 이어받음 {carried}건', basis)
        self.assertIn('(문장 수정 전 판정 이어받음)', basis)
        self.assertEqual(status(self.state), 'approved')

    def test_an_ai_doubt_on_an_unchanged_sentence_is_not_lost_by_editing_another_one(self):
        """문장을 고치면 AI 결과가 지워진다. 의심을 보기 전에 누른 '일치'가 의심 없이 이어지면 안 된다."""
        for seen in (False, True):
            with self.subTest(seen=seen):
                state = make_state()
                finish_everything(state)
                ai_answers(state, 'contradicts_in_context')
                if seen:
                    judge_doubted(state)
                text = doubted(state)[0]['sentence']['text']
                state.pop('semantic_result')
                edit_like_app(state, self.target)
                self.assertEqual([row['sentence']['text'] for row in doubted(state)], [text])
                judged = sr.progress(state, fr.synchronize(state), issues_of(state))[2]
                self.assertEqual(doubted(state)[0]['sentence']['sentence_id'] in judged, seen)

    def test_commentary_confirmations_carry_so_no_extra_click_resets_verdicts(self):
        confirmed = [row for row in self.state['evidence_candidates']['sentences']
                     if sentence_scope(self.state, row['start'], row['text'])[0] == 'commentary']
        self.assertTrue(confirmed)
        _, carried = edit_like_app(self.state, self.target)
        self.assertEqual(commentary_candidates(self.state, spans(self.state['draft'])), [])
        for row in self.state['evidence_candidates']['sentences']:
            if row['text'] in {c['text'] for c in confirmed}:
                kind, reason = sentence_scope(self.state, row['start'], row['text'])
                self.assertEqual(kind, 'commentary')
                self.assertTrue(reason.endswith('(문장 수정 전 결정 이어받음)'))
        _, _, judged = sr.progress(self.state, fr.synchronize(self.state), issues_of(self.state))
        self.assertEqual(len(judged), carried)

    def test_sentences_later_in_the_same_subheading_are_judged_again(self):
        """독립 검토 재현: 9번에 다른 기관 문장을 덧붙이면, 몇 문장 뒤(11·12번)도 그 기관 이야기로 읽힐 수 있다.

        고친 문장 바로 앞(8번)부터 같은 소제목 끝까지 다시 판정하고, 다른 소제목(3~7번)만 이어받는다."""
        numbers = {row['number'] for row in self.before.values()}
        self.assertTrue({3, 4, 5, 6, 7, 8, 9, 10, 11, 12} <= numbers)
        old = [s['text'] for s in self.state['evidence_candidates']['sentences']]
        _, carried = edit_like_app(self.state, 9, '. 한편 부산시도 비슷한 도구를 도입했습니다.')
        self.assertEqual(carried, 5)
        _, _, judged = sr.progress(self.state, fr.synchronize(self.state), issues_of(self.state))
        kept = {s['text'] for s in self.state['evidence_candidates']['sentences'] if s['sentence_id'] in judged}
        self.assertEqual(kept, set(old[2:7]))  # 3~7번
        for number in (8, 10, 11, 12):
            self.assertNotIn(old[number - 1], kept)

    def test_recheck_runs_to_the_end_without_a_later_subheading(self):
        rows = [dict(sentence_id=str(n), text=t) for n, t in
                enumerate(['가.', '## 소제목 나.', '다.', '라.', '## 다음 마.', '바.'])]
        self.assertEqual(inline_edit.recheck_indices(rows, {'2'}), {1, 2, 3})
        self.assertEqual(inline_edit.recheck_indices(rows, {'5'}), {4, 5})
        self.assertEqual(inline_edit.recheck_indices(rows, {'0'}), {0})
        self.assertEqual(inline_edit.recheck_indices(rows[2:4], {'2'}), {0, 1})

    def test_commentary_next_to_the_edit_stays_confirmed(self):
        """해설 확인은 고친 문장 외에는 이어받는다. 범위 안이라고 다시 물으면 '해설로 확인'이 검수 세션을 새로 시작해
        이어받은 판정이 모두 지워지기 때문이다. 해설 확인은 숫자·인용·고유명 없는 문장만 다시 기록된다(set_scope)."""
        edit_like_app(self.state, 12)
        self.assertEqual(commentary_candidates(self.state, spans(self.state['draft'])), [])

    def test_new_app_finding_on_a_carried_sentence_needs_a_new_verdict(self):
        _, carried = edit_like_app(self.state, self.target)
        book = self.state['evidence_candidates']
        data = self.state[sr.STATE]
        sentence = next(s for s in book['sentences'] if s['sentence_id'] in data['rows']
                        and book['selections'].get(s['sentence_id']))
        candidate = next(c for c in sentence['candidates']
                         if c['candidate_id'] == book['selections'][sentence['sentence_id']])
        candidate['numeric_review'] = {'differences': [{'kind': 'amount', 'claim': ['30만 원'], 'source': ['50만 원']}]}
        _, _, judged = sr.progress(self.state, fr.synchronize(self.state), issues_of(self.state))
        self.assertEqual(len(judged), carried - 1)
        self.assertNotIn(sentence['sentence_id'], judged)

    def test_judging_a_carried_row_again_drops_the_carried_mark(self):
        edit_like_app(self.state, self.target)
        epoch = fr.synchronize(self.state).epoch
        sid = self.state[sr.STATE]['carried'][0]
        row = next(r for r in sr.fact_rows(self.state, issues_of(self.state)) if r['sentence']['sentence_id'] == sid)
        self.assertTrue(sr.set_row(self.state, epoch, sid, sr.default_option(row), sr.MATCH))
        self.assertNotIn(sid, self.state[sr.STATE]['carried'])

    def test_no_previous_verdicts_means_nothing_carried(self):
        state = make_state()
        _, carried = edit_like_app(state, self.target)
        self.assertEqual(carried, 0)

    def test_duplicate_sentences_are_never_matched_by_text(self):
        rows = [dict(sentence_id='a', text='같은 문장입니다.'), dict(sentence_id='b', text='같은 문장입니다.'),
                dict(sentence_id='c', text='다른 문장입니다.')]
        self.assertEqual(set(inline_edit.unique_texts(rows)), {'다른 문장입니다.'})


class InlineEditPageTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.post = patch('gemini_operating.post_gemini').start()
        self.addCleanup(patch.stopall)
        self.app = AppTest.from_string(app_source(Path(self.folder.name), routed=True), default_timeout=30)
        for key, value in make_state().items():
            self.app.session_state[key] = value
        self.app.run()
        self.app.sidebar.radio(key='workspace_page').set_value('final_simple').run()
        self.assertFalse(self.app.exception)

    def state(self, key, default=None):
        try:
            return self.app.session_state[key]
        except KeyError:
            return default

    def edit_boxes(self):
        return [w for w in self.app.text_area if w.label == '고칠 문장']

    def save(self, index, value):
        self.edit_boxes()[index].set_value(value)
        [b for b in self.app.button if b.label == '수정 저장'][index].click().run()
        self.assertFalse(self.app.exception)

    def test_edit_records_history_relinks_locally_and_restarts_review(self):
        first = sr.fact_rows(make_state())[0]['sentence']
        linked_before = len(self.state('evidence_candidates')['selections'])
        self.assertTrue(linked_before)
        next(b for b in self.app.button if b.label == '일치').click().run()
        self.assertEqual(len(self.state(sr.STATE)['rows']), 1)
        box = self.edit_boxes()[0]
        self.assertNotIn('[자료 ID:', box.value)
        typed = box.value.rstrip('.') + ' 고쳤습니다.'
        self.save(0, typed)
        history = self.state('draft_revision_history')
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['before_sentence'], first['text'])
        draft = self.state('draft')
        self.assertIn(inline_edit.rebuild(first['text'], typed), draft)
        self.assertEqual(draft.count('[자료 ID:'), make_state()['draft'].count('[자료 ID:'))  # 인용 표기 보존
        book = self.state('evidence_candidates')
        state = make_state(draft)
        self.assertEqual(book['context_revision'],
                         context_revision(draft, state['manual_sources'], state['draft_title']))
        self.assertTrue(book.get('auto_links'))  # 자동 연결도 다시 함
        self.assertIsNotNone(self.state('semantic_review'))  # 로컬 점검(4A)도 다시 함
        self.assertFalse(self.state(sr.STATE, {}).get('rows'))  # 판정은 처음부터
        self.assertTrue(any('고치고 수정 이력에 남겼습니다' in s.value for s in self.app.success))
        self.assertTrue(any(e.label.endswith('방금 고친 문장') for e in self.app.expander))
        finish = next(b for b in self.app.button if b.label == '최종 검수 완료')
        self.assertTrue(finish.disabled)
        self.post.assert_not_called()

    def test_far_verdict_is_carried_and_marked_on_screen(self):
        next(b for b in reversed(self.app.button) if b.label == '일치').click().run()
        self.assertEqual(len(self.state(sr.STATE)['rows']), 1)
        box = self.edit_boxes()[0]
        self.save(0, box.value.rstrip('.') + ' 고쳤습니다.')
        self.assertEqual(len(self.state(sr.STATE)['rows']), 1)
        self.assertTrue(any('판정은 이어받았습니다' in s.value for s in self.app.success))
        self.assertTrue(any('문장 수정 전 판정 이어받음' in c.value for c in self.app.caption))
        self.post.assert_not_called()

    def test_rejected_input_changes_nothing(self):
        draft = self.state('draft')
        self.save(0, '앞 ' + MARK + ' 표기를 직접 넣었습니다.')
        self.assertTrue(any(inline_edit.NO_MARKER_TYPING in e.value for e in self.app.error))
        self.assertEqual(self.state('draft'), draft)
        self.assertEqual(self.state('draft_revision_history', []), [])

    def test_stale_links_offer_local_relink_button(self):
        self.app.session_state['draft'] = self.state('draft') + '\n추가 문장입니다.'
        self.app.run()
        self.assertFalse(self.app.exception)
        self.assertEqual(self.edit_boxes(), [])
        relink = next(b for b in self.app.button if b.label == '근거 다시 연결')
        relink.click().run()
        self.assertFalse(self.app.exception)
        book = self.state('evidence_candidates')
        self.assertIsNotNone(book)
        self.assertTrue(book.get('auto_links'))
        self.assertTrue(self.edit_boxes())
        self.post.assert_not_called()


if __name__ == '__main__':
    unittest.main()
