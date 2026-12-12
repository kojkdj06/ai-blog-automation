"""Use the real entry point with mutually exclusive Streamlit panels."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from content_quality import STATE as QUALITY_STATE
from recovery import RecoveryStore
from recovery_restore import RESTORE_TRANSACTION, RestoreTransaction
from workspace_ui import PAGE, PAGES, VISIT, guarded, widget_key


class WorkspaceNavigationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = AppTest.from_string(app_source(self.root, routed=True)).run()
        self.state = self.app.session_state
        self.assertFalse(self.app.exception)

    def go(self, screen):
        self.app.sidebar.radio(key=PAGE).set_value(screen).run()
        self.assertFalse(self.app.exception)

    def click(self, label):
        next(item for item in self.app.button if item.label == label).click().run()
        self.assertFalse(self.app.exception)

    def test_all_screens_mount_only_their_actions_without_external_effects(self):
        markers = dict(zip(PAGES, ('새 작업 저장', 'Tavily 검색 1회 승인', '예시 원고 생성',
                                   '원고 재검증', '로컬 품질 점검 시작',
                                   '최종 검수 완료', '항목 검토 기록', 'OAuth 설정 불러오기'), strict=False))
        with (
            patch('openai_writer._post') as generate,
            patch('openai_review.post_response') as review,
            patch('research.get_search_provider') as search,
            patch('blogger_ui.BloggerConnection.connect') as connect,
            patch('blogger_ui.BloggerConnection.list_blogs') as list_blogs,
            patch('blogger_draft.BloggerDraftClient.create_draft') as send,
        ):
            for screen in (*PAGES, 'home'):
                with self.subTest(screen=screen):
                    self.go(screen)
                    labels = {item.label for item in self.app.button}
                    self.assertFalse(labels.intersection(set(markers.values()) - {markers.get(screen)}))
                    if screen in ('home', 'sources', 'draft', 'facts', 'quality', 'blogger'):
                        self.assertIn(markers[screen], labels)
            for call in (generate, review, search, connect, list_blogs, send):
                call.assert_not_called()
        self.assertFalse(self.state['publication_ready'])

    def test_editor_value_and_current_approval_survive_navigation_until_edit(self):
        self.go('draft')
        first_visit = self.state[VISIT]
        editor = widget_key(self.state, 'draft')
        body = '가상 원고입니다.'
        self.app.text_area(key=editor).set_value(body).run()
        self.go('facts')
        self.assertNotIn(editor, self.state)
        self.app.checkbox(key=widget_key(self.state, 'approval')).check().run()
        self.assertTrue(self.state['approval'])
        self.go('home')
        self.go('draft')
        self.assertNotEqual(self.state[VISIT], first_visit)
        self.assertEqual(self.app.text_area(key=widget_key(self.state, 'draft')).value, body)
        self.assertTrue(self.state['approval'])
        for edited in ('수정한 가상 원고입니다.', body):
            self.app.text_area(key=widget_key(self.state, 'draft')).set_value(edited).run()
            self.assertFalse(self.state['approval'])
        self.go('facts')
        self.assertFalse(self.app.checkbox(key=widget_key(self.state, 'approval')).value)

    def test_dashboard_link_routes_and_old_visit_cannot_mutate_after_return_or_block(self):
        self.app.text_input(key=widget_key(self.state, 'topic')).set_value('가상 주제').run()
        home_visit = self.state[VISIT]
        callback = Mock()
        old_action = guarded(self.state, home_visit, callback)
        self.click('2. 자료 모으기 화면 열기')
        self.assertEqual(self.state[PAGE], 'sources')
        self.go('home')
        old_action()
        callback.assert_not_called()
        current_action = guarded(self.state, self.state[VISIT], callback)
        current_action()
        callback.assert_called_once()
        self.state[RESTORE_TRANSACTION] = RestoreTransaction('blocked')
        current_action()
        callback.assert_called_once()
        with patch.object(RecoveryStore, 'save') as save:
            self.app.run()
        save.assert_not_called()
        self.assertFalse(self.app.button)
        self.assertFalse(self.app.sidebar.radio)

    def test_quality_progress_survives_a_visit_and_invalidates_on_edit(self):
        self.go('draft')
        editor = widget_key(self.state, 'draft')
        self.app.text_area(key=editor).set_value('가상 공고문입니다.').run()
        self.go('quality')
        self.click('로컬 품질 점검 시작')
        session = self.state[QUALITY_STATE]
        self.go('home')
        self.assertTrue(any('**품질 평가** 진행 중' in entry.value for entry in self.app.markdown))
        self.go('quality')
        self.assertEqual(self.state[QUALITY_STATE], session)
        self.assertTrue(any('평가한 항목 없음 · 점수 미산정' in entry.value for entry in self.app.markdown))
        self.go('draft')
        self.app.text_area(key=widget_key(self.state, 'draft')).set_value('가상 수정 공고문입니다.').run()
        self.go('quality')
        self.assertNotEqual(self.state[QUALITY_STATE].epoch, session.epoch)
        self.assertIn('로컬 품질 점검 시작', [item.label for item in self.app.button])

    def test_navigation_leaves_work_and_saved_file_unchanged(self):
        self.app.text_input(key=widget_key(self.state, 'topic')).set_value('가상 주제').run()
        self.click('새 작업 저장')
        path, = (self.root / 'data').glob('blog_*.json')
        before = path.read_bytes()
        work = self.state['active_work_id']
        book = deepcopy(self.state['document_states'])
        for screen in ('settings', 'facts', 'quality', 'final', 'blogger', 'home'):
            self.go(screen)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.state['active_work_id'], work)
        self.assertEqual(self.state['document_states'], book)
        self.assertTrue(any('수동 저장 확인' in item.value for item in self.app.caption))
