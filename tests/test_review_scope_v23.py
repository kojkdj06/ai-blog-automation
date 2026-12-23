"""Verification scope confirmations, historical records, and authority boundaries."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from final_review import STATE as FINAL_STATE
from recovery_restore import prepare_restored_state
from review_scope import STATE, classify, set_scope, synchronize_scope
from review_scope_records import HISTORY, MAX_REASON, validate_scope_history
from storage import read_work_json
import test_review_scope_v22 as v22

CLAIMS, DRAFT = v22.CLAIMS, v22.DRAFT

WINDOWS = ('아래에서 주요 내용을 살펴보겠습니다.', '신청 전 안내 사항을 확인해 주세요.')
CONFIRMABLE = '함께 내용을 살펴볼까요?'
REASON = '원고의 진행을 안내하는 표현으로 별도의 사실 진술이 없습니다.'


class ScopeConfirmationTests(unittest.TestCase):
    def test_auto_forms_match_whole_sentence_without_hiding_added_facts(self):
        for text in WINDOWS:
            self.assertEqual(classify(text)[0], 'transition')
        for text in (WINDOWS[0].rstrip('.') + ' 신청자는 만 19세 이상이어야 합니다.',
                     WINDOWS[1].rstrip('.') + ' 대상은 가상시 주민입니다.',
                     '2026년 12월 4일 신청 마감입니다.', '지원금은 30만원입니다.',
                     '정부는 작년부터 이 사업을 운영합니다.', '선정된 경우에만 신청할 수 있습니다.'):
            with self.subTest(text=text):
                self.assertNotEqual(classify(text)[0], 'transition')
                state = {'draft': text}
                epoch = synchronize_scope(state).epoch
                self.assertFalse(set_scope(state, epoch, 0, 'transition', REASON))
                self.assertNotIn(HISTORY, state)

    def test_requires_reason_records_changes_and_rejects_stale_epoch(self):
        state = {'draft': CONFIRMABLE, 'approval': True, 'approved_version': 'old', 'checked': ['old']}
        original = synchronize_scope(state)
        self.assertEqual(classify(CONFIRMABLE)[0], 'uncertain')
        for reason in (' ', 'x' * (MAX_REASON + 1)):
            self.assertFalse(set_scope(state, original.epoch, 0, 'transition', reason))
        self.assertTrue(state['approval'])
        self.assertTrue(set_scope(state, original.epoch, 0, 'transition', REASON))
        self.assertEqual(state[HISTORY][0]['reason'], REASON)
        self.assertFalse(state['approval'])
        self.assertEqual(state['approved_version'], '')
        self.assertIsNone(state['checked'])
        self.assertFalse(set_scope(state, original.epoch, 0, None))
        self.assertTrue(set_scope(state, state[STATE].epoch, 0, None))
        self.assertEqual([record['outcome'] for record in state[HISTORY]], ['transition', 'automatic'])
        validate_scope_history(state[HISTORY])
        with self.assertRaises(ValueError):
            validate_scope_history([{**state[HISTORY][0], 'reason': REASON + ' ' * MAX_REASON}])


class ScopeConfirmationUITests(unittest.TestCase):
    app = v22.QuickReviewV22Tests.app
    checks = v22.QuickReviewV22Tests.checks

    def go(self, app, page):
        app.sidebar.radio(key='workspace_page').set_value(page).run()
        self.assertFalse(app.exception)

    def confirm(self, app, container, reason):
        next(w for w in container.text_input if w.label == '안내 문장으로 제외하는 사유').set_value(reason)
        next(w for w in container.button if w.label == '안내 문장으로 확인').click().run()
        self.assertFalse(app.exception)

    def test_two_windows_lines_leave_six_manual_checks_available_with_single_source(self):
        original = DRAFT + '\n' + '\n'.join(WINDOWS)
        for source_text, enabled in (
                (None, {'source', 'numbers', 'dates', 'scope', 'privacy', 'draft'}),
                ('\n'.join(CLAIMS).replace('30만', '35만'), {'dates', 'scope', 'privacy', 'draft'})):
            with self.subTest(source_text=source_text), TemporaryDirectory() as root:
                args = {'draft': original}
                if source_text:
                    args['source_text'] = source_text
                app = self.app(Path(root), **args)
                self.assertEqual(len(app.session_state['evidence_candidates']['selections']), 5)
                checks = self.checks(app)
                self.assertEqual({k for k, w in checks.items() if not w.disabled}, enabled)
                self.assertFalse(any(w.value for w in checks.values()))
                self.assertTrue(any('상충 여부는 미평가' in w.value for w in app.info))
                if source_text:
                    self.assertTrue(any('금액(원) 비교에서 불일치' in w.value for w in app.warning))

    def test_uncertain_confirmation_recalculates_and_edit_aba_never_revives_it(self):
        original = DRAFT + '\n' + CONFIRMABLE
        with TemporaryDirectory() as root:
            app = self.app(Path(root), draft=original)
            self.assertEqual({k for k, w in self.checks(app).items() if not w.disabled}, {'privacy', 'draft'})
            self.go(app, 'facts')
            next(w for w in app.checkbox if w.label.startswith('사용자 승인')).check().run()
            group = next(e for e in app.expander if e.label == '판단 불확실 문장 · 1개')
            self.assertTrue(any(row.value == CONFIRMABLE for row in group.text))
            self.confirm(app, group, REASON)
            self.assertFalse(app.session_state['approval'])
            self.assertEqual(app.session_state[HISTORY][-1]['sentence'], CONFIRMABLE)
            self.assertFalse(any(e.label.startswith('판단 불확실 문장') for e in app.expander))
            self.go(app, 'final')
            self.assertEqual({k for k, w in self.checks(app).items() if w.disabled}, {'conflicts'})
            self.checks(app)['numbers'].check().run()
            self.assertIn('numbers', app.session_state[FINAL_STATE].reviews)
            self.go(app, 'draft')
            for draft in (original.replace('30만', '35만'), original):
                next(w for w in app.text_area if w.label == '원고').set_value(draft).run()
            self.assertFalse(app.session_state[STATE].overrides)
            self.assertFalse(app.session_state[FINAL_STATE].reviews)
            self.assertFalse(app.session_state['approval'])
            self.assertEqual(app.session_state[HISTORY][-1]['reason'], REASON)

    def test_explicit_confirmation_survives_save_and_reload_but_not_recovery(self):
        with TemporaryDirectory() as root:
            path = Path(root)
            app = self.app(path, draft=DRAFT + '\n' + WINDOWS[0])
            self.go(app, 'facts')
            group = next(e for e in app.expander if e.label == '문장 분류 확인 · 안내·전환'
                         and any(w.key.endswith(f'_{len(DRAFT) + 1}_reason') for w in e.text_input))
            self.confirm(app, group, REASON)
            decided = app.session_state[STATE].overrides
            self.assertEqual(decided, {len(DRAFT) + 1: ('transition', REASON)})
            next(w for w in app.checkbox if w.label.startswith('사용자 승인')).check().run()
            self.assertTrue(app.session_state['approval'])
            self.go(app, 'home')
            next(w for w in app.button if w.label == '새 작업 저장').click().run()
            self.assertFalse(app.session_state['approval'])
            self.assertEqual(app.session_state[STATE].overrides, decided)
            saved = read_work_json(next((path / 'data').glob('blog_*.json')))
            self.assertEqual(saved['v0.2'][HISTORY][-1]['reason'], REASON)
            self.assertFalse(saved['v0.2']['approval'])
            restored = prepare_restored_state(saved, new_work_id=str(uuid4()), created_at='2026-11-21T09:00:00+09:00')
            self.assertEqual(restored[HISTORY], saved['v0.2'][HISTORY])
            self.assertNotIn(STATE, restored)
            self.assertFalse(restored['approval'])
            next(w for w in app.button if w.label == '불러오기').click().run()
            self.assertEqual(app.session_state[HISTORY], saved['v0.2'][HISTORY])
            self.assertEqual(app.session_state[STATE].overrides, decided)
            self.assertFalse(app.session_state['approval'])
