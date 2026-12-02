"""Offline tests for the quality rubric, its current inputs, and its session UI."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.runtime.scriptrunner_utils.exceptions import StopException
from streamlit.runtime.state.session_state_proxy import SessionStateProxy
from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from content_quality import (CRITERIA, MANUAL, STATE, apply_action, confirm_claim,
                             diagnose, references, score, synchronize)
from evidence_candidates import build_candidates, select_candidate
from manual_sources import make_source
from recovery_restore import RESTORE_TRANSACTION, RestoreTransaction, restore_incomplete
from storage import read_work_json
import test_recovery_restore as recovery_fixtures
import test_semantic_session as semantic_fixtures


NAME = '가상 청년월세 지원사업'
CLAIM = f'{NAME} 지원금은 월 20만원입니다.'
TITLE = f'{NAME} 지원금 30만원'
SOURCE = f'{NAME} 지원금은 월 10만원입니다.'


class RubricTests(unittest.TestCase):
    def test_diagnostics_keep_offsets_and_do_not_grade_length_lists_or_quotes(self):
        repeated = '같은 안내입니다.'
        draft = f'   신청 안내\r\n\r\n- 준비물\r\n- 신분 확인\r\n\r\n> 원문 인용\r\n' + (
            '가' * 1600 + '.\n\n' + repeated + '\n' + repeated)
        report = diagnose('안내', draft)
        self.assertEqual(len(report['paragraphs']), 4)
        self.assertGreater(max(end - start for start, end, _ in report['sentences']), 1500)
        self.assertTrue(all(draft[start:end] == text for start, end, text in report['sentences']))
        self.assertEqual([draft[start:end] for start, end in report['duplicates'][0]], [repeated] * 2)
        short = diagnose('공지', '신청은 내일부터입니다.')
        self.assertEqual(len(short['sentences']), 1)
        self.assertEqual(score(report['sentences'], {}, {})['pending'], 100)
        self.assertEqual(score(short['sentences'], {}, {})['pending'], 100)

    def test_amount_and_date_discrepancies_are_hints_with_normalized_values(self):
        draft = '지원금은 200,000원이며 마감은 2026-05-02입니다.'
        self.assertEqual(diagnose('지원금 20만원, 2026년 5월 2일', draft)['differences'], {})
        diff = diagnose('지원금 30만원, 2026년 5월 3일', draft)['differences']
        self.assertEqual(diff['amount'], (['300000'], ['200000']))
        self.assertEqual(diff['date'], (['5월3일'], ['5월2일']))
        self.assertEqual(diagnose('지원금 20만원', '모집 예정입니다.')['differences'], {})

    def test_exact_current_citation_required_for_either_factual_verdict(self):
        source = make_source('가상 안내', '가상 기관', text=SOURCE)
        for outcome in ('confirmed', 'error'):
            with self.subTest(outcome=outcome):
                with self.assertRaises(ValueError):
                    confirm_claim(outcome, '대조', [source], source['source_id'], CLAIM)
                with self.assertRaises(ValueError):
                    confirm_claim(outcome, '', [source], source['source_id'], SOURCE)
                with self.assertRaises(ValueError):
                    confirm_claim(outcome, '대조', [{**source, 'sha256': '0' * 64}], source['source_id'], SOURCE)
        check = confirm_claim('error', '금액이 다름', [source], source['source_id'], SOURCE)
        self.assertEqual((check.start, check.end, check.source_id), (0, len(SOURCE), source['source_id']))
        repeated = make_source('반복 안내', '가상 기관', text=SOURCE + '\n' + SOURCE)
        with self.assertRaises(ValueError):
            confirm_claim('confirmed', '대조', [repeated], repeated['source_id'], SOURCE)

    def test_partial_points_unassessed_excluded_full_and_error_precedence(self):
        self.assertEqual(sum(criterion[2] for criterion in CRITERIA.values()), 100)
        sentences = diagnose('', CLAIM + '\n요약 안내')['sentences']
        source = make_source('가상 안내', '가상 기관', text=CLAIM)
        checked = confirm_claim('confirmed', '대조 확인', [source], source['source_id'], CLAIM)
        partial = score(sentences, {0: checked}, {'identity': ('evaluated', 200, '일부 식별 정보')})
        self.assertEqual((partial['points'], partial['evaluated'], partial['pending'], partial['total']),
                         (200, 4, 96, None))
        scope = {0: checked, sentences[1][0]: confirm_claim('nonclaim', '소제목', [])}
        grades = {key: ('evaluated', CRITERIA[key][2] * 100, '사람 근거') for key in MANUAL}
        self.assertEqual(score(sentences, scope, grades)['total'], 10000)
        self.assertIsNone(score(sentences, scope, grades, ('확인된 검수 지적',))['total'])
        contrary = make_source('가상 정정 안내', '가상 기관', text=SOURCE)
        issue = confirm_claim('error', '금액이 다름', [contrary], contrary['source_id'], SOURCE)
        failed = score(sentences, {**scope, 0: issue}, grades)
        self.assertEqual(failed['errors'], {0: issue})
        self.assertIsNone(failed['total'])
        excluded = score(sentences, scope, {**grades, 'next_steps': ('excluded', None, '안내 전용')})
        self.assertEqual((excluded['evaluated'], excluded['excluded'], excluded['total']), (95, 5, None))


class ReferenceTests(unittest.TestCase):
    select = semantic_fixtures.SessionTests.select

    def test_only_current_candidate_selection_and_meaning_review_are_visible(self):
        semantic_fixtures.SessionTests.setUp(self)
        state, root = self.state, self.root
        state.update(draft=CLAIM, draft_title=TITLE, manual_sources=[make_source(NAME, '가상 기관', text=CLAIM)])
        semantic_fixtures.ss.synchronize(state)
        semantic_fixtures.ss.action(state, root, 'local')
        self.select()
        semantic_fixtures.SessionTests.consent(self)
        prepared = state['semantic_preview']
        draft, title, sources = (state[key] for key in ('draft', 'draft_title', 'manual_sources'))
        book = build_candidates(draft, sources, title, method='lexical_v5')
        sentence = book['sentences'][0]
        choice = sentence['candidates'][0]
        state['evidence_candidates'] = select_candidate(book, sentence['sentence_id'], choice['candidate_id'])
        data = semantic_fixtures.response_data(prepared)
        state['semantic_result'] = semantic_fixtures.parse_response(semantic_fixtures.envelope(data), prepared)
        with patch('openai_review.post_response') as post:
            refs = references(state, root)
            self.assertEqual(refs['semantic'], {0: ['supports_in_context']})
            self.assertEqual(refs['selected'][0], choice)
            state['semantic_result']['ai_result']['assessments'][0]['citations'][0]['text'] = '변조'
            self.assertFalse(references(state, root)['semantic'])
            state['semantic_result'] = semantic_fixtures.parse_response(semantic_fixtures.envelope(data), prepared)
            state['draft_title'] = '다른 제목'
            stale = references(state, root)
            self.assertFalse(stale['semantic'])
            self.assertFalse(stale['selected'])
            post.assert_not_called()

    def test_each_input_change_and_restore_invalidate_old_epochs(self):
        with TemporaryDirectory() as dir_name:
            root = Path(dir_name)
            source = make_source(NAME, '가상 기관', text=CLAIM)
            book = build_candidates(CLAIM, [source], TITLE, method='lexical_v5')
            first = book['sentences'][0]
            selected = select_candidate(book, first['sentence_id'], first['candidates'][0]['candidate_id'])
            inputs = dict(draft=CLAIM, draft_title=TITLE, manual_sources=[source],
                          evidence_candidates=book, active_work_id='A')
            for key, changed in [('draft', '새 안내'), ('draft_title', '새 제목'),
                                 ('manual_sources', [{**source, 'publisher': '수정 기관'}]),
                                 ('evidence_candidates', selected), ('active_work_id', 'B'),
                                 ('semantic_result', {'invalid_example': True})]:
                with self.subTest(key=key):
                    state = {**inputs}
                    self.assertTrue(apply_action(state, root, synchronize(state)[0].epoch, 'start'))
                    epoch = state[STATE].epoch
                    state[key] = changed
                    self.assertFalse(apply_action(state, root, epoch, 'criterion'))
                    state[key] = inputs.get(key)
                    self.assertFalse(apply_action(state, root, epoch, 'criterion'))
                    self.assertIsNone(state[STATE].reference_hash)
            state = {**inputs}
            self.assertTrue(apply_action(state, root, synchronize(state)[0].epoch, 'start'))
            old = state[STATE].epoch
            state[RESTORE_TRANSACTION] = RestoreTransaction('blocked')
            self.assertFalse(apply_action(state, root, old, 'start'))
            self.assertNotIn(STATE, state)


class QualityUITests(unittest.TestCase):
    def click(self, label):
        next(button for button in self.app.button if button.label == label).click().run()
        self.assertFalse(self.app.exception)

    def start(self):
        self.click('로컬 품질 점검 시작')
        self.assertIsNotNone(self.app.session_state[STATE].reference_hash)
        self.assertTrue(any('**품질 평가** 진행 중' in item.value for item in self.app.markdown))

    def grade(self):
        prefix = 'quality_' + self.app.session_state[STATE].epoch
        self.app.selectbox(key=prefix + '_criterion_id').select('clarity')
        self.app.selectbox(key=prefix + '_grade').select('half')
        self.app.text_input(key=prefix + '_criterion_reason').set_value('신청 조건의 주어가 모호함')
        self.click('품질 평가 항목 기록')
        self.assertIn('평가한 범위 5점 중 2.5점 · 미평가 95점 · 적용 제외 0점',
                      [item.value for item in self.app.markdown])

    def test_unscored_and_actual_zero_are_distinct(self):
        with TemporaryDirectory() as root:
            self.app = AppTest.from_string(app_source(root))
            self.app.session_state['draft'] = CLAIM
            self.app.run()
            self.start()
            self.assertTrue(any(m.value.startswith('평가한 항목 없음 · 점수 미산정') for m in self.app.markdown))
            prefix = 'quality_' + self.app.session_state[STATE].epoch
            self.app.selectbox(key=prefix + '_criterion_id').select('clarity')
            self.app.selectbox(key=prefix + '_grade').select('zero')
            self.app.text_input(key=prefix + '_criterion_reason').set_value('가상 항목의 기준 미충족')
            self.click('품질 평가 항목 기록')
            self.assertTrue(any(m.value.startswith('평가한 범위 5점 중 0점') for m in self.app.markdown))
            self.assertFalse(any(m.value.startswith('평가한 항목 없음') for m in self.app.markdown))

    def test_partial_and_error_display_stay_separate_from_approval(self):
        with TemporaryDirectory() as root, patch('openai_review.post_response') as post:
            source = make_source('가상 공고', '가상 기관', text=SOURCE)
            self.app = AppTest.from_string(app_source(root))
            self.app.session_state['draft'] = CLAIM
            self.app.session_state['draft_title'] = TITLE
            self.app.session_state['manual_sources'] = [source]
            self.app.run()
            self.app.checkbox(key='approval').check().run()
            self.start()
            self.grade()
            prefix = 'quality_' + self.app.session_state[STATE].epoch
            prefix += '_at_0'
            self.app.selectbox(key=prefix + '_disposition').select('error')
            self.app.selectbox(key=prefix + '_source').select(source['source_id'])
            self.app.text_area(key=prefix + '_quote').set_value(SOURCE)
            self.app.text_input(key=prefix + '_claim_reason').set_value('등록 원문과 금액이 다릅니다.')
            self.click('문장 대조 기록')
            self.assertIn(0, self.app.session_state[STATE].claims)
            self.assertTrue(any('확인한 오류' in item.value for item in self.app.warning))
            self.assertFalse(any('품질 종합 점수' in item.value for item in self.app.markdown))
            self.assertTrue(self.app.checkbox(key='approval').value)
            self.assertFalse(self.app.session_state['publication_ready'])
            self.app.text_area(key='draft').set_value('다른 가상 원고').run()
            self.app.text_area(key='draft').set_value(CLAIM).run()
            self.assertIsNone(self.app.session_state[STATE].reference_hash)
            self.assertTrue(any('**품질 평가** 미시작' in item.value for item in self.app.markdown))
            post.assert_not_called()

    def test_save_same_work_reload_and_auto_snapshot_restore_do_not_revive_quality(self):
        recovery_fixtures.RestoreUITests.setUp(self)
        self.start()
        self.grade()
        self.app.checkbox(key='approval').check().run()
        self.click('기존 작업 변경사항 저장')
        saved = read_work_json(self.manual)
        self.assertFalse(any('quality' in key for key in saved['v0.2']))
        self.click('불러오기')
        self.assertTrue(self.app.checkbox(key='approval').value)
        self.assertIsNone(self.app.session_state[STATE].reference_hash)
        self.start()
        self.grade()
        self.click('선택한 후보를 새 미저장 작업으로 복구')
        self.assertEqual(self.app.text_area(key='draft').value, self.original.work['원고'])
        self.assertIsNone(self.app.session_state[STATE].reference_hash)
        self.assertFalse(self.app.checkbox(key='approval').value)
        self.assertFalse(self.app.session_state['publication_ready'])
        self.assertEqual(self.original_path.read_bytes(), self.original_bytes)

    def test_recovery_rollback_does_not_restore_quality_state(self):
        recovery_fixtures.RestoreUITests.setUp(self)
        self.start()
        self.grade()
        epoch = self.app.session_state[STATE].epoch
        setter = SessionStateProxy.__setitem__
        interrupted = False

        def interrupt_once(proxy, key, value):
            nonlocal interrupted
            if key == 'draft' and not interrupted:
                interrupted = True
                raise StopException()
            return setter(proxy, key, value)

        with patch.object(SessionStateProxy, '__setitem__', interrupt_once):
            self.click('선택한 후보를 새 미저장 작업으로 복구')
        self.assertTrue(interrupted)
        self.assertTrue(restore_incomplete(self.app.session_state))
        self.app.run()
        self.assertFalse(self.app.exception)
        self.assertEqual(self.app.text_area(key='draft').value, self.old_draft)
        self.assertFalse(restore_incomplete(self.app.session_state))
        self.assertNotEqual(self.app.session_state[STATE].epoch, epoch)
        self.assertIsNone(self.app.session_state[STATE].reference_hash)
        self.assertEqual(self.original_path.read_bytes(), self.original_bytes)
