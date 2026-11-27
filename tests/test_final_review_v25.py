"""Integrated human review on the routed Final screen."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from final_review import ACK, ITEMS, STAGES, STATE, apply_stage, card_epoch
from final_review_display import comparison_rows, comparison_table
import test_review_scope_v22 as fixtures


class IntegratedReviewTests(unittest.TestCase):
    app = fixtures.QuickReviewV22Tests.app
    snapshot = fixtures.QuickReviewV22Tests.snapshot

    def settings(self, app):
        return {key: next(b for b in app.button if b.label == label)
                for key, label in (('source', '출처 및 자료 확인 완료'), ('facts', '핵심 사실 대조 확인 완료'),
                                   ('content', '개인정보와 최종 원고 확인 완료'))}

    def test_three_stage_route_and_single_source_ack_keep_separate_outcomes(self):
        with TemporaryDirectory() as root, patch('openai_review.post_response') as post:
            app = self.app(Path(root))
            self.assertEqual([m.value for m in app.markdown if m.value.startswith('### ')],
                             ['### ' + title for title, _ in STAGES.values()])
            self.assertEqual(len(app.session_state['evidence_candidates']['selections']), 5)
            self.assertFalse(app.session_state[STATE].reviews)
            self.assertTrue(self.settings(app)['facts'].disabled)
            for stage in ('source', 'content'):
                self.settings(app)[stage].click().run()
            self.assertEqual(set(app.session_state[STATE].reviews), {'source', 'privacy', 'draft'})
            self.assertTrue(any('제목 적절성 · 미평가' in w.value for w in app.text))
            self.assertEqual(sum(w.value == fixtures.DRAFT for w in app.text), 1)
            next(b for b in app.button if b.label == '상충 정보 미평가 사유 확인').click().run()
            self.assertEqual(app.session_state[ACK], app.session_state[STATE].epoch)
            self.assertNotIn('conflicts', app.session_state[STATE].reviews)
            self.settings(app)['facts'].click().run()
            self.assertEqual(set(app.session_state[STATE].reviews), set(ITEMS) - {'conflicts'})
            self.assertTrue(any(c.value.startswith('검수 단계 3/3') for c in app.caption))
            self.assertIn('최종 검수 상태: 보류', [m.value for m in app.markdown])
            self.assertFalse(app.session_state['publication_ready'])
            self.assertFalse(app.session_state.get('approval', False))
            post.assert_not_called()

    def test_positive_two_sources_and_old_stage_callback_after_aba(self):
        with TemporaryDirectory() as root:
            app = self.app(Path(root), second_source=fixtures.SOURCE + '\n이 공고는 문의 창구를 별도로 안내합니다.')
            initial = app.session_state[STATE]
            tokens = tuple(card_epoch(initial, item) for item in STAGES['facts'][1])
            for stage in STAGES:
                self.settings(app)[stage].click().run()
            self.assertEqual(set(app.session_state[STATE].reviews), set(ITEMS))
            self.assertIn('최종 검수 상태: 검수 완료', [m.value for m in app.markdown])
            app.sidebar.radio(key='workspace_page').set_value('draft').run()
            for updated in (fixtures.DRAFT.replace('30만', '35만'), fixtures.DRAFT):
                next(widget for widget in app.text_area if widget.label == '원고').set_value(updated).run()
            self.assertFalse(app.session_state[STATE].reviews)
            self.assertFalse(apply_stage(self.snapshot(app), 'facts', initial.epoch, tokens))

    def test_acknowledgement_cannot_bypass_incomplete_or_conflicting_items(self):
        variants = (
            {'source_text': fixtures.SOURCE.replace('30만', '35만')},
            {'source_text': fixtures.SOURCE.replace('1인당', '가구당')},
            {'source_text': fixtures.SOURCE.replace('12월 4일', '12월 5일')},
            {'source_text': fixtures.SOURCE.replace(fixtures.CLAIMS[4], '')},
            {'second_source': fixtures.SOURCE.replace('30만', '35만')},
        )
        for inputs in variants:
            with self.subTest(inputs=inputs), TemporaryDirectory() as root:
                app = self.app(Path(root), **inputs)
                ack = next((b for b in app.button if b.label == '상충 정보 미평가 사유 확인'), None)
                if ack:
                    ack.click().run()
                self.assertTrue(self.settings(app)['facts'].disabled)
                current = app.session_state[STATE]
                tokens = tuple(card_epoch(current, item) for item in STAGES['facts'][1])
                snapshot = self.snapshot(app)
                snapshot[ACK] = current.epoch  # Acknowledgement alone must not bypass blockers.
                self.assertFalse(apply_stage(snapshot, 'facts', current.epoch, tokens))
                self.assertFalse(app.session_state[STATE].reviews)

    def test_unselected_candidate_draft_persists_on_rerun_and_navigation_then_expires(self):
        with TemporaryDirectory() as root:
            app = self.app(Path(root))
            book = app.session_state['evidence_candidates']
            app.session_state['evidence_candidates'] = {**book, 'selections': {}}
            app.run()

            def basis():
                return next((w for w in app.text_area if w.label == '금액·수치 대조 근거'), None)

            self.assertIn('미선택 후보', basis().value)
            self.assertIn('30만 원', basis().value)
            old_key = basis().key
            basis().set_value('사람이 수정한 비교 초안').run()
            app.run()
            self.assertEqual(basis().value, '사람이 수정한 비교 초안')
            app.sidebar.radio(key='workspace_page').set_value('home').run()
            app.sidebar.radio(key='workspace_page').set_value('final').run()
            self.assertEqual(basis().value, '사람이 수정한 비교 초안')
            self.assertNotIn('numbers', app.session_state[STATE].reviews)
            app.sidebar.radio(key='workspace_page').set_value('draft').run()
            for updated in (fixtures.DRAFT.replace('30만', '35만'), fixtures.DRAFT):
                next(widget for widget in app.text_area if widget.label == '원고').set_value(updated).run()
            app.sidebar.radio(key='workspace_page').set_value('final').run()
            self.assertNotIn(old_key, app.session_state)
            self.assertNotIn('numbers', app.session_state[STATE].reviews)
            if basis():
                self.assertNotIn('사람이 수정한', basis().value)

    def test_privacy_locations_and_quality_report_are_read_only(self):
        draft = fixtures.DRAFT + '\n연락처는 test@example.invalid입니다.'
        with TemporaryDirectory() as root:
            app = self.app(Path(root), draft=draft)
            self.assertTrue(any(f'본문 {draft.index("test@") + 1}자부터' in w.value for w in app.text))
            self.assertTrue(any(c.value.startswith('미검사') for c in app.caption))
            self.assertTrue(any('사실 정확성 및 근거 충실도 · 미평가' in w.value for w in app.text))
            self.assertFalse(app.session_state[STATE].reviews)
            app.sidebar.radio(key='workspace_page').set_value('quality').run()
            next(b for b in app.button if b.label == '로컬 품질 점검 시작').click().run()
            item = next(w for w in app.selectbox if w.label == '평가 기준')
            item.select('clarity')
            next(w for w in app.selectbox if w.label == '충족 수준').select('half')
            next(w for w in app.text_input if w.label == '항목 판정 근거').set_value('가상 평가 기준')
            next(b for b in app.button if b.label == '품질 평가 항목 기록').click().run()
            app.sidebar.radio(key='workspace_page').set_value('final').run()
            self.assertTrue(any('문장 가독성 · 2.5/5점 · 미평가 2개' == row.value for row in app.text))
            self.assertFalse(app.session_state[STATE].reviews)

    def test_table_wraps_and_escapes_untrusted_full_exclusion(self):
        claim = '같은 해 동일 사업 수혜자는 신청 대상에서 제외됩니다.'
        source = '같은 해 동일 사업 수혜자는 신청 대상에서 제외되지 않으며, 정정 공고의 추가 조건을 확인해야 합니다.'
        rows = comparison_rows('scope', [({'text': claim}, {'excerpt': source})])
        self.assertIn(source, str(rows))
        markup = comparison_table([{'항목':'예시', '원고': '<script>unsafe</script>',
                                     '원문': source, '비교 결과': '추가 확인 필요'}])
        self.assertIn('overflow-wrap:anywhere', markup)
        self.assertIn('&lt;script&gt;', markup)
        self.assertNotIn('<script>', markup)
