"""Use the real entry point with mutually exclusive Streamlit panels."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from recovery import RecoveryStore
from recovery_restore import RESTORE_TRANSACTION, RestoreTransaction
from workspace_ui import PAGE, PAGES, VISIT, bind, go_to, guarded, new_visit, widget_key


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
                                   '원고 재검증',
                                   '최종 검수 완료', '항목 검토 기록', 'OAuth 설정 불러오기'), strict=False))
        with (
            patch('gemini_operating.post_gemini') as ask_ai,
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
                    if screen in ('home', 'sources', 'draft', 'facts', 'blogger'):
                        self.assertIn(markers[screen], labels)
            for call in (ask_ai, search, connect, list_blogs, send):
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

    def test_text_typed_right_before_leaving_the_screen_is_kept(self):
        # The browser sends the text box and the menu together when the menu click ends the typing.
        self.go('draft')
        self.app.text_area(key=widget_key(self.state, 'draft')).set_value('메뉴를 누르기 직전의 원고')
        self.go('sources')
        self.assertEqual(self.state['draft'], '메뉴를 누르기 직전의 원고')
        self.go('draft')
        self.app.text_area(key=widget_key(self.state, 'draft')).set_value('다음 단계를 누르기 직전의 원고')
        self.click('다음 단계: 4. 검수·게시용 원고 →')
        self.assertEqual(self.state['draft'], '다음 단계를 누르기 직전의 원고')

    def test_typed_text_counts_after_leaving_the_screen_but_not_after_opening_another_work(self):
        events, state = [], {PAGE: 'draft', 'draft': ''}
        new_visit(state)

        def text_area(label, *, key, on_change):
            events.append(on_change)
            state[key] = '늦게 도착한 글'

        def arrives_after(first):
            with patch('streamlit.session_state', state):
                bind(text_area, '원고', key='draft')
            state['draft'] = ''
            first()
            events.pop()()
            return state['draft']

        self.assertEqual(arrives_after(lambda: go_to(state, 'sources')), '늦게 도착한 글')
        self.assertEqual(arrives_after(lambda: new_visit(state)), '')
        self.assertEqual(arrives_after(lambda: (go_to(state, 'home'), new_visit(state))), '')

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

    def test_navigation_leaves_work_and_saved_file_unchanged(self):
        self.app.text_input(key=widget_key(self.state, 'topic')).set_value('가상 주제').run()
        self.click('새 작업 저장')
        path, = (self.root / 'data').glob('blog_*.json')
        before = path.read_bytes()
        work = self.state['active_work_id']
        book = deepcopy(self.state['document_states'])
        for screen in ('settings', 'facts', 'final', 'blogger', 'home'):
            self.go(screen)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.state['active_work_id'], work)
        self.assertEqual(self.state['document_states'], book)
        self.assertTrue(any('저장 상태 · 저장됨' in item.value for item in self.app.caption))
