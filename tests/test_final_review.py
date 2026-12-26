"""Synthetic checklist and Streamlit lifecycle tests."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.runtime.state.session_state_proxy import SessionStateProxy
from streamlit.runtime.scriptrunner_utils.exceptions import StopException
from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from evidence_candidates import build_candidates, select_candidate
from final_review import (EVIDENCE_ITEMS, ITEMS, STATE, ItemReview, SemanticFailure, apply_action, decide,
                          apply_quick_check, card_epoch, review_revision, synchronize)
from manual_sources import make_source
from recovery_restore import RESTORE_TRANSACTION, RestoreTransaction, restore_incomplete
from storage import read_work_json
import test_recovery_restore as recovery_tests
import test_semantic_session as semantic_tests
from gemini_fixture import SEND, review_answer
from test_gemini_operating import response
from test_semantic_review import response_data


SOURCE_TEXT = '지원 금액은 월 60만 원입니다.'


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.checked = {item: ItemReview('confirmed') for item in ITEMS}

    def test_rejection_hold_approval_order_and_required_human_checks(self):
        self.assertEqual(decide(self.checked), ('approved', ()))
        self.assertEqual(decide({})[0], 'hold')
        self.assertEqual(decide(self.checked, has_source=False)[0], 'hold')
        self.assertEqual(decide(self.checked, has_draft=False)[0], 'hold')
        incomplete = {**self.checked, 'privacy': ItemReview('issue')}
        self.assertEqual(decide(incomplete)[0], 'hold')
        incomplete['numbers'] = ItemReview('issue', '공고 수치와 다름')
        self.assertEqual(decide(incomplete, failed_items={'dates'}), (
            'rejected', (('confirmed_issue', 'numbers'),)))

    def test_gemini_failure_requires_explicit_independent_review_for_affected_item(self):
        state = {'draft': SOURCE_TEXT}
        epoch = synchronize(state).epoch
        for item in ITEMS:
            self.assertTrue(apply_action(state, epoch, item, 'confirmed'))
        self.assertTrue(apply_action(state, epoch, 'numbers', 'failed'))
        self.assertTrue(apply_action(state, epoch, 'numbers', 'confirmed'))
        self.assertFalse(apply_action(state, epoch, 'numbers', 'manual', '   '))
        self.assertEqual(decide(state[STATE].reviews, failed_items=state[STATE].failed_items), (
            'hold', (('ai_failure', 'numbers'),)))
        self.assertTrue(apply_action(state, epoch, 'numbers', 'manual', '원문 공고의 월 60만 원 확인'))
        self.assertEqual(decide(state[STATE].reviews, failed_items=state[STATE].failed_items)[0],
                         'approved')
        self.assertTrue(apply_action(state, epoch, 'numbers', 'issue', '원문 정정 공고 확인'))
        self.assertFalse(apply_action(state, epoch, 'numbers', 'confirmed'))
        self.assertEqual(decide(state[STATE].reviews)[0], 'rejected')

    def test_in_app_semantic_failure_latches_without_ai_defining_a_finding(self):
        state = {'semantic_result': {'outcome': 'contradicts_in_context'},
                 'semantic_epoch': 'current-ai-epoch'}
        session = synchronize(state)
        self.assertFalse(session.reviews)
        self.assertFalse(session.failed_items)
        for phase in ('failed', 'uncertain'):
            state.update(semantic_attempt={'phase': phase}, semantic_failure=SemanticFailure(
                review_revision(state), state['semantic_epoch'], 'result', phase))
            session = synchronize(state)
            self.assertEqual(session.pending_items, EVIDENCE_ITEMS)
            self.assertEqual(decide(session.reviews, failed_items=session.pending_items)[0], 'hold')
            self.assertTrue(apply_action(state, session.epoch, 'numbers', 'manual', '원문 대조'))
            self.assertIn('numbers', synchronize(state).reviews)
            state.pop('semantic_attempt')
            self.assertEqual(synchronize(state).pending_items, EVIDENCE_ITEMS)

    def test_stale_or_resolved_failure_cannot_restore_previous_checks(self):
        state = dict(draft='A', semantic_epoch='current', semantic_error='표시 문구만 있음')
        original = synchronize(state)
        for item in ITEMS:
            self.assertTrue(apply_action(state, original.epoch, item, 'confirmed'))
        self.assertEqual(decide(synchronize(state).reviews)[0], 'approved')
        state['semantic_failure'] = SemanticFailure(original.revision, 'old', 'preflight', 'old')
        self.assertEqual(decide(synchronize(state).reviews)[0], 'approved')

        state['semantic_failure'] = SemanticFailure(original.revision, 'current', 'preflight', 'new',
                                                    resolved=True)
        resolved = synchronize(state)
        self.assertFalse(resolved.pending_items)
        self.assertEqual(decide(resolved.reviews)[0], 'hold')
        self.assertFalse(apply_action(state, original.epoch, 'source', 'manual', '이전 폼'))

        state['semantic_failure'] = SemanticFailure(original.revision, 'current', 'result', 'failed')
        self.assertEqual(synchronize(state).pending_items, EVIDENCE_ITEMS)
        state['draft'] = 'B'
        self.assertFalse(synchronize(state).pending_items)
        self.assertNotIn('semantic_failure', state)
        state['draft'] = 'A'
        self.assertFalse(synchronize(state).pending_items)
        self.assertFalse(synchronize(state).reviews)
        self.assertFalse(apply_action(state, resolved.epoch, 'source', 'confirmed'))

    def test_callback_rechecks_input_work_and_recovery_before_recording(self):
        source = make_source('푸른꿈사업', '가상 기관', text=SOURCE_TEXT)
        candidates = build_candidates(SOURCE_TEXT, [source], '푸른꿈사업', method='lexical_v5')
        sentence = candidates['sentences'][0]
        selected = select_candidate(candidates, sentence['sentence_id'],
                                    sentence['candidates'][0]['candidate_id'])
        original = dict(draft=SOURCE_TEXT, active_work_id='A', manual_sources=[source],
                        evidence_candidates=candidates, document_states={'results': {}})
        for key, value in (
            ('draft', '변경된 원고'), ('draft_title', '새 제목'), ('active_work_id', 'B'),
            ('manual_sources', []), ('document_states', {'results': {'new': {}}}),
            ('evidence_candidates', selected),
        ):
            with self.subTest(key=key):
                state = dict(original)
                old = synchronize(state).epoch
                self.assertTrue(apply_action(state, old, 'draft', 'confirmed'))
                state[key] = value
                self.assertFalse(apply_action(state, old, 'draft', 'confirmed'))
                state = {**state, **original}
                returned = synchronize(state)
                self.assertFalse(returned.reviews)
                self.assertNotEqual(returned.epoch, old)
        state = dict(original)
        old = synchronize(state).epoch
        state[RESTORE_TRANSACTION] = RestoreTransaction('applying')
        self.assertFalse(apply_action(state, old, 'draft', 'confirmed'))
        self.assertNotIn(STATE, state)


    def test_quick_checkbox_rejects_consumed_token_and_aba_callback(self):
        state = {'active_work_id': 'work', 'draft': SOURCE_TEXT}
        original = synchronize(state)
        token = card_epoch(original, 'draft')
        self.assertTrue(apply_quick_check(state, original.epoch, 'draft', token, True))
        updated = state[STATE]
        self.assertFalse(apply_quick_check(state, original.epoch, 'draft', token, False))
        self.assertEqual(state[STATE].reviews['draft'].outcome, 'confirmed')
        current_token = card_epoch(updated, 'draft')
        self.assertTrue(apply_quick_check(state, updated.epoch, 'draft', current_token, False))
        self.assertNotIn('draft', state[STATE].reviews)
        state['draft'] = '수정한 원고'
        synchronize(state)
        state['draft'] = SOURCE_TEXT
        synchronize(state)
        self.assertFalse(apply_quick_check(state, updated.epoch, 'draft', current_token, True))
        self.assertFalse(state[STATE].reviews)


class FinalReviewUITests(unittest.TestCase):
    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def quick(self, item):
        epoch = self.app.session_state[STATE].epoch
        return next(c for c in self.app.checkbox if c.key and c.key.startswith(f'final_review_check_{epoch}_{item}_'))

    def link_current_source(self):
        self.click('근거 후보 탐색')
        choice = next(w for w in self.app.selectbox if (w.key or '').startswith('candidate_choice_'))
        sentence = self.app.session_state['evidence_candidates']['sentences'][0]
        choice.select(sentence['candidates'][0]['candidate_id']).run()

    def linked_semantic_fixture(self):
        semantic_tests.ReviewUITests.setUp(self)
        self.app.session_state['manual_sources'] = [
            make_source('푸른꿈사업', '가상 기관', url='https://www.example.org/notice',
                        text=self.app.session_state['draft'])]
        self.app.text_input(key='draft_title').set_value('푸른꿈사업').run()
        self.link_current_source()
        semantic_tests.ReviewUITests.preview(self)

    def submit(self, item, outcome='confirmed', basis=''):
        if outcome == 'confirmed':
            checkbox = self.quick(item)
            if checkbox.disabled and item in ('dates', 'scope', 'conflicts'):
                self.submit(item, 'manual', '가상 공고에서 이 항목의 적용 범위 또는 자료 한계를 검토함')
                return
            self.assertFalse(checkbox.disabled)
            checkbox.check().run()
            self.assertFalse(self.app.exception)
            return
        prefix = 'final_review_' + self.app.session_state[STATE].epoch
        self.app.selectbox(key=prefix + '_item').select(item)
        self.app.selectbox(key=prefix + '_outcome').select(outcome)
        self.app.text_input(key=prefix + '_basis').set_value(basis)
        self.click('항목 검토 기록')

    def assert_status(self, text):
        self.assertIn('최종 검수 상태: ' + text, [item.value for item in self.app.markdown])
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_ui_status_separate_and_review_comes_back_with_the_same_file(self):
        with TemporaryDirectory() as root:
            self.app = AppTest.from_string(app_source(root))
            self.app.session_state['draft'] = SOURCE_TEXT
            self.app.session_state['manual_sources'] = [
                make_source('푸른꿈사업', '가상 기관', text=SOURCE_TEXT)]
            self.app.session_state['draft_title'] = '푸른꿈사업'
            self.app.run()
            self.assertTrue(self.quick('source').disabled)
            self.link_current_source()
            self.assert_status('보류')
            for item in ITEMS:
                self.submit(item)
            self.assert_status('검수 완료')
            self.assertFalse(self.app.session_state.get('approval', False))
            self.submit('numbers', 'failed')
            self.assert_status('보류')
            self.submit('numbers', 'manual', '등록 원문 금액 직접 확인')
            self.assert_status('검수 완료')
            self.submit('numbers', 'issue', '정정 공고와 대조')
            self.assert_status('반려')

            self.app.text_area(key='draft').set_value('다른 원고').run()
            self.app.text_area(key='draft').set_value(SOURCE_TEXT).run()
            self.assert_status('보류')
            self.assertFalse(self.app.session_state[STATE].reviews)

            self.app.checkbox(key='approval').check().run()
            self.click('새 작업 저장')
            old_work = self.app.session_state['active_work_id']
            self.submit('draft')
            old_epoch = self.app.session_state[STATE].epoch
            self.click('불러오기')
            self.assertEqual(self.app.session_state['active_work_id'], old_work)
            self.assertTrue(self.app.session_state['approval'])
            self.assertNotEqual(self.app.session_state[STATE].epoch, old_epoch)
            self.assertEqual(set(self.app.session_state[STATE].reviews), {'draft'})  # saved by itself after the click
            self.assert_status('보류')
            saved = read_work_json(next((Path(root) / 'data').glob('blog_*.json')))
            self.assertEqual(set(saved['v0.2']['final_review_record']['reviews']), {'draft'})

    def test_numeric_discrepancy_requires_independent_review_with_reason(self):
        with TemporaryDirectory() as root:
            self.app = AppTest.from_string(app_source(root))
            self.app.session_state['draft'] = SOURCE_TEXT
            self.app.session_state['draft_title'] = '푸른꿈사업'
            self.app.session_state['manual_sources'] = [
                make_source('푸른꿈사업', '가상 기관', text=SOURCE_TEXT.replace('60만', '30만'))]
            self.app.run()
            self.link_current_source()
            self.assertTrue(self.quick('numbers').disabled)
            self.assertTrue(any('금액(원) 비교에서 불일치가 의심' in w.value for w in self.app.warning))
            self.submit('numbers', 'manual')
            self.assertNotIn('numbers', self.app.session_state[STATE].reviews)
            self.assert_status('보류')
            self.submit('numbers', 'issue', '가상 공고의 금액은 30만 원입니다.')
            self.assert_status('반려')
            self.assertTrue(self.quick('numbers').disabled)

    def test_preflight_failure_changes_approved_review_to_hold(self):
        self.linked_semantic_fixture()
        for item in ITEMS:
            self.submit(item)
        self.assert_status('검수 완료')
        with patch('semantic_session.prepare_current', side_effect=ValueError('가상 원본 오류')), \
                patch(SEND) as post:
            self.click('실제 전송 미리보기 생성')
        post.assert_not_called()
        self.assertIn('semantic_error', self.app.session_state)
        self.assert_status('보류')
        self.assertTrue(self.quick('source').disabled)
        self.assertNotIn('source', self.app.session_state[STATE].reviews)
        self.assert_status('보류')
        for item in EVIDENCE_ITEMS:
            self.submit(item, 'manual', '등록 원문을 직접 대조함')
        self.assert_status('검수 완료')

    def test_failed_result_revalidation_changes_approved_review_to_hold(self):
        self.linked_semantic_fixture()
        state = self.app.session_state
        key = 'semantic_consent_' + state['semantic_consent_epoch']
        self.app.checkbox(key=key).check().run()
        with patch(SEND,
                   return_value=review_answer(state['semantic_preview'])) as post:
            self.click('AI 의미 대조 실행')
        post.assert_called_once()
        for item in ITEMS:
            self.submit(item)
        self.assert_status('검수 완료')

        with patch('semantic_session.validate_result', side_effect=ValueError('가상 응답 오류')), \
                patch(SEND) as post:
            self.app.run()
        post.assert_not_called()
        self.assertNotIn('semantic_result', state)
        self.assert_status('보류')
        failure = state['semantic_failure']
        self.assertEqual(failure.stage, 'result')
        self.click('새 요청 준비 (새 동의 필요)')
        # The same content is never sent twice, so the new request takes a wider context.
        self.app.radio(key='semantic_radius_' + state['semantic_epoch']).set_value(400).run()
        self.click('실제 전송 미리보기 생성')
        self.assertEqual(state['semantic_failure'], failure)
        self.assert_status('보류')
        consent_key = 'semantic_consent_' + state['semantic_consent_epoch']
        self.app.checkbox(key=consent_key).check().run()
        with patch(SEND,
                   return_value=review_answer(state['semantic_preview'])) as post:
            self.click('AI 의미 대조 실행')
        post.assert_called_once()
        self.assertTrue(state['semantic_failure'].resolved)
        self.assertFalse(state[STATE].pending_items)
        self.assert_status('보류')  # Revalidation alone does not reinstate human checks.

    def test_meaning_review_bad_citation_and_timeout_hold_without_post_retry(self):
        for case in ('bad_citation', 'timeout'):
            with self.subTest(case=case):
                self.linked_semantic_fixture()
                for item in ITEMS:
                    self.submit(item)
                self.assert_status('검수 완료')
                state = self.app.session_state
                key = 'semantic_consent_' + state['semantic_consent_epoch']
                self.app.checkbox(key=key).check().run()
                if case == 'bad_citation':
                    data = response_data(state['semantic_preview'])
                    data['assessments'][0]['citations'][0]['text'] = '가상 원문에 없는 인용'
                    outcome = dict(return_value=response(data))
                else:
                    outcome = dict(side_effect=TimeoutError('가상 연결 시간 초과'))
                with patch(SEND, **outcome) as post:
                    self.click('AI 의미 대조 실행')
                    self.app.run()
                post.assert_called_once()
                self.assertNotIn('semantic_result', state)
                self.assertEqual(state[STATE].pending_items, EVIDENCE_ITEMS)
                self.assert_status('보류')

    def test_interrupted_restore_cannot_revive_final_review(self):
        recovery_tests.RestoreUITests.setUp(self)
        self.submit('draft')
        old = self.app.session_state[STATE].epoch
        setter = SessionStateProxy.__setitem__

        def interrupt(proxy, key, value):
            if key == 'draft':
                raise StopException()
            return setter(proxy, key, value)

        with patch.object(SessionStateProxy, '__setitem__', interrupt):
            recovery_tests.RestoreUITests.restore(self)
        self.assertTrue(restore_incomplete(self.app.session_state))
        self.app.run()
        self.assertFalse(self.app.exception)
        self.assertFalse(restore_incomplete(self.app.session_state))
        self.assertEqual(self.app.session_state['draft'], self.old_draft)
        self.assertNotEqual(self.app.session_state[STATE].epoch, old)
        self.assertFalse(self.app.session_state[STATE].reviews)
        self.assertEqual(self.original_path.read_bytes(), self.original_bytes)
