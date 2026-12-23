"""Context-linked evidence and human quick checks with conservative local scope."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from evidence_candidates import CURRENT_METHOD, build_candidates, select_candidate, validate_book
from final_review import (STATE, SemanticFailure, apply_action, apply_quick_check,
                          card_epoch, review_revision, synchronize)
from manual_sources import make_source
from review_scope import STATE as SCOPE_STATE, classify, set_scope

TITLE = '가상 청년 학습비 지원사업'
CLAIMS = (
    '지원 금액은 1인당 30만 원입니다.',
    '모집 인원은 50명입니다.',
    '신청 기간은 2026년 11월 23일부터 12월 4일까지입니다.',
    '지원 대상은 가상시 거주 만 19~34세 미취업 청년입니다.',
    '같은 해 동일 사업 수혜자는 신청 대상에서 제외됩니다.',
)
SOURCE = '\n'.join(CLAIMS)
TRANSITIONS = ('아래 내용을 차례대로 살펴봅니다.', '자세한 사항은 등록 공고를 확인하세요.')
DRAFT = '\n'.join((*CLAIMS, *TRANSITIONS))


def sample(method=CURRENT_METHOD, *, source_text=SOURCE, draft=DRAFT, copied=False, second_source=None, skip_date=False):
    sources = [make_source(TITLE, '가상 기관', text=source_text)]
    if copied or second_source is not None:
        sources.append(make_source(TITLE, '가상 기관 2', text=source_text if copied else second_source))
    book = build_candidates(draft, sources, TITLE, method=method)
    for row in book['sentences']:
        choices = [candidate for candidate in row['candidates']
                   if candidate['source_id'] == sources[0]['source_id']]
        if choices and not (skip_date and row['text'] == CLAIMS[2]):
            exact = next((candidate for candidate in choices if candidate['match_kind'] == 'substring'), choices[0])
            book = select_candidate(book, row['sentence_id'], exact['candidate_id'])
    return dict(draft=draft, draft_title=TITLE, manual_sources=sources, evidence_candidates=book)


class ScopePolicyTests(unittest.TestCase):
    def test_five_claims_link_without_auto_promoting_legacy_candidates(self):
        old, new = sample('lexical_v5'), sample()
        for count, state in ((4, old), (5, new)):
            book = state['evidence_candidates']
            self.assertEqual(len(book['selections']), count)
            self.assertIs(validate_book(book, DRAFT, state['manual_sources'], TITLE), book)
        old_exclusion = old['evidence_candidates']['sentences'][4]
        self.assertFalse(old_exclusion['candidates'])
        self.assertTrue(old_exclusion['review_candidates'])
        new_exclusion = new['evidence_candidates']['sentences'][4]
        candidate, = new_exclusion['candidates']
        self.assertEqual(SOURCE[candidate['start']:candidate['end']], CLAIMS[4])
        self.assertIn('제외 문맥', candidate['classification']['reason'])

    def test_wrong_or_ambiguous_business_year_organizer_and_target_stay_blocked(self):
        cases = [
            ('가상 청년 학습비 바우처사업', SOURCE, DRAFT),
            (TITLE, SOURCE.replace('2026년', '2025년'), DRAFT),
            (TITLE, SOURCE.replace('2026년 ', ''), DRAFT.replace('2026년 ', '')),
            ('2025 ' + TITLE, SOURCE, DRAFT),
            (TITLE, SOURCE.replace('가상시 거주', '별빛시 거주'), DRAFT),
            (TITLE, SOURCE.replace('미취업 청년', '재직 근로자'), DRAFT),
            (TITLE, SOURCE.replace('19~34세', '20~39세'), DRAFT),
            (TITLE, '주관: 별빛시\n' + SOURCE, '주관: 가상시\n' + DRAFT),
            (TITLE, SOURCE + '\n달빛장학사업 공고입니다.', DRAFT),
            (TITLE, SOURCE + '\n동일 사업 수혜자도 신청 가능합니다.', DRAFT),
            (TITLE, SOURCE.replace('신청 대상에서 제외됩니다.', '신청할 수 있습니다.'), DRAFT),
        ]
        for title, source, draft in cases:
            with self.subTest(title=title, source=source):
                sources = [make_source(title, '가상 기관', text=source)]
                book = build_candidates(draft, sources, TITLE, method=CURRENT_METHOD)
                exclusion = next(row for row in book['sentences'] if row['text'] == CLAIMS[4])
                self.assertFalse(exclusion['candidates'])

    def test_scope_changes_do_not_clear_current_errors_or_ai_failures(self):
        state = sample()
        state['semantic_epoch'] = 'current'
        base = synchronize(state)
        start = DRAFT.index(TRANSITIONS[0])
        state['semantic_failure'] = SemanticFailure(base.revision, 'current', 'result', 'failed')
        failed = synchronize(state)
        self.assertTrue(apply_action(state, failed.epoch, 'numbers', 'issue', '정정 공고 대조'))
        self.assertTrue(set_scope(state, state[SCOPE_STATE].epoch, start, 'uncertain'))
        changed = synchronize(state)
        self.assertTrue(changed.pending_items)
        self.assertEqual(changed.reviews['numbers'].outcome, 'issue')
        self.assertNotEqual(changed.epoch, failed.epoch)

    def test_clear_transitions_only_and_mixed_factual_claims_stay_in_scope(self):
        for text in TRANSITIONS:
            self.assertEqual(classify(text)[0], 'transition')
        for text in ('아래 내용을 살펴봅니다만 50명을 모집합니다.', '자세한 사항은 공고를 확인하세요, 신청 마감은 12월 4일입니다.'):
            self.assertEqual(classify(text)[0], 'claim')
        self.assertEqual(classify('청년에게 유리하게 달라졌습니다.')[0], 'uncertain')


class QuickReviewV22Tests(unittest.TestCase):
    def app(self, root, **options):
        app = AppTest.from_string(app_source(root, routed=True))
        for key, value in sample(**options).items():
            app.session_state[key] = value
        app.run()
        app.sidebar.radio(key='workspace_page').set_value('final').run()
        self.assertFalse(app.exception)
        return app

    def snapshot(self, app):
        keys = ('active_work_id', 'topic', 'references', 'draft_title', 'draft', 'manual_sources',
                'document_states', 'evidence_candidates', 'candidate_widget_epoch',
                'semantic_review', 'semantic_result', 'semantic_epoch', STATE, SCOPE_STATE)
        return {key: app.session_state[key] for key in keys if key in app.session_state}

    def checks(self, app):
        return {key: next(box for box in app.checkbox if box.key and '_final_review_check_' in box.key
                          and f"_{app.session_state[STATE].epoch}_{key}_" in box.key)
                for key in ('source', 'numbers', 'dates', 'scope', 'conflicts', 'privacy', 'draft')}

    def test_normal_checks_keep_conflicts_unassessed_and_invalidate_on_edit(self):
        with TemporaryDirectory() as root, patch('gemini_operating.post_gemini') as post:
            app = self.app(Path(root), copied=True)
            checks = self.checks(app)
            self.assertEqual({key for key, box in checks.items() if box.disabled}, {'conflicts'})
            self.assertFalse(any(box.value for box in checks.values()))
            for key in ('source', 'numbers', 'dates', 'scope'):
                self.checks(app)[key].check().run()
            self.assertEqual(set(app.session_state[STATE].reviews), {'source', 'numbers', 'dates', 'scope'})
            self.assertFalse(app.session_state['publication_ready'])
            self.assertIn('최종 검수 상태: 보류', [row.value for row in app.markdown])
            app.sidebar.radio(key='workspace_page').set_value('draft').run()
            for draft in (DRAFT.replace('30만', '35만'), DRAFT):
                next(w for w in app.text_area if w.label == '원고').set_value(draft).run()
            self.assertFalse(app.session_state[STATE].reviews)
            post.assert_not_called()

    def test_distinct_matching_sources_allow_explicit_checks_for_all_cards(self):
        with TemporaryDirectory() as root:
            app = self.app(Path(root), second_source=SOURCE + '\n이 공고는 문의 창구를 별도로 안내합니다.')
            self.assertFalse(any(box.disabled or box.value for box in self.checks(app).values()))
            self.assertTrue(any(e.label == '출처 간 상충 정보 확인' for e in app.expander))
            for key in self.checks(app):
                self.checks(app)[key].check().run()
            self.assertIn('최종 검수 상태: 검수 완료', [row.value for row in app.markdown])
            self.assertFalse(app.session_state.get('approval', False))
            self.assertFalse(app.session_state['publication_ready'])

    def test_missing_and_conflicting_evidence_cannot_be_quick_checked(self):
        for options, blocked in (
            ({'source_text': SOURCE.replace('30만', '35만')}, 'numbers'),
            ({'skip_date': True}, 'dates'),
            ({'second_source': SOURCE.replace('30만', '35만')}, 'conflicts'),
        ):
            with self.subTest(blocked=blocked), TemporaryDirectory() as root:
                app = self.app(Path(root), **options)
                self.assertTrue(self.checks(app)[blocked].disabled)
                current = app.session_state[STATE]
                self.assertEqual(current.revision, review_revision(self.snapshot(app)))
                self.assertFalse(apply_quick_check(self.snapshot(app), current.epoch, blocked,
                                                   card_epoch(current, blocked), True))
                if blocked == 'dates':
                    self.assertFalse(self.checks(app)['numbers'].disabled)
                if blocked == 'numbers':
                    self.assertTrue(any('금액(원) 비교에서 불일치' in w.value for w in app.warning))
                if blocked == 'conflicts':
                    self.assertTrue(any('자료 간 발췌가 다릅니다' in w.value for w in app.warning))

    def test_legacy_book_is_readable_and_new_selection_requires_current_search(self):
        with TemporaryDirectory() as root:
            app = self.app(Path(root), method='lexical_v5')
            app.sidebar.radio(key='workspace_page').set_value('facts').run()
            options = [w for w in app.selectbox if w.label == '근거 후보 선택 (사실 검증 아님)']
            self.assertTrue(options)
            self.assertTrue(all(w.disabled and w.value for w in options))
            next(w for w in app.button if w.label == '근거 후보 탐색').click().run()
            book = app.session_state['evidence_candidates']
            self.assertEqual(book['method'], CURRENT_METHOD)
            self.assertFalse(book['selections'])
            self.assertTrue(any(not w.disabled for w in app.selectbox if w.label == '근거 후보 선택 (사실 검증 아님)'))

    def test_scope_escalation_is_explicit_and_old_callbacks_stay_revoked(self):
        with TemporaryDirectory() as root:
            app = self.app(Path(root))
            self.checks(app)['numbers'].check().run()
            old = app.session_state[STATE]
            app.sidebar.radio(key='workspace_page').set_value('facts').run()
            scope = app.session_state[SCOPE_STATE]
            start = DRAFT.index(TRANSITIONS[0])
            self.assertFalse(set_scope(self.snapshot(app), scope.epoch, start, 'transition'))
            field = next(w for w in app.selectbox if w.label == '검증 범위 조정' and w.key.endswith(f'_{start}'))
            field.select('uncertain').run()
            self.assertFalse(app.session_state[STATE].reviews)
            self.assertFalse(set_scope(self.snapshot(app), scope.epoch, start, None))
            field = next(w for w in app.selectbox if w.label == '검증 범위 조정' and w.key.endswith(f'_{start}'))
            field.select(None).run()
            self.assertFalse(apply_quick_check(self.snapshot(app), old.epoch, 'numbers',
                                               card_epoch(old, 'numbers'), True))
