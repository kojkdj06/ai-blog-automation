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
from review_scope import commentary_candidates, confirm_commentary
from evidence_candidates import spans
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
    for row in sr.fact_rows(state):
        verdict = sr.FIX if row['number'] == fix_number else outcome
        assert sr.set_row(state, epoch, row['sentence']['sentence_id'], sr.default_option(row), verdict)
    assert sr.set_conflicts(state, epoch, sr.NO_CONFLICT)
    for item in ('privacy', 'draft'):
        assert sr.set_check(state, epoch, item, True)
    return epoch


def status(state):
    return fr.refresh_view(state)[4]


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


class SimpleReviewPageTests(unittest.TestCase):
    def test_page_renders_and_finish_is_disabled_until_judged(self):
        with TemporaryDirectory() as root, patch('openai_review.post_response') as post:
            app = AppTest.from_string(app_source(Path(root), routed=True))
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


if __name__ == '__main__':
    unittest.main()
