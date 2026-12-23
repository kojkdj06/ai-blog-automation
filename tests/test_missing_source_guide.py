"""4단계(간편 검수) 화면: 등록 원문이 없을 때의 안내와 원문 등록 순서에 따른 흐름.

12/16 실제 사용에서 원문 없이 예시 원고를 만든 뒤 4단계로 오면 문장 상자와 '이 문장 고치기'가 0개이고
안내가 부족했다. 원문을 먼저 등록하면 정상이다. 두 흐름을 화면 그대로(AppTest) 남긴다.
외부 호출 없음: Mock 예시 원고만 쓰고 네트워크를 막는다.
"""
from pathlib import Path
import re
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
import simple_review as sr
from workspace_ui import PAGES

ROOT = Path(__file__).resolve().parents[1]
SOURCE_TEXT = '청년 지원 사업의 2026년 기본 지원 금액은 월 60만 원입니다. 지원 대상은 만 19~34세입니다.'


class GuideTextTests(unittest.TestCase):
    def test_no_source_shows_the_registration_steps(self):
        for draft in ('', '원고 문장입니다.'):
            with self.subTest(draft=draft):
                self.assertEqual(sr.missing_input_guide({'draft': draft}), sr.NO_SOURCE_STEPS)

    def test_empty_draft_with_sources_points_to_step_3(self):
        state = {'manual_sources': [{'source_id': 'a'}], 'draft': '  \n'}
        self.assertEqual(sr.missing_input_guide(state), sr.NO_DRAFT_STEPS)

    def test_nothing_shown_when_sources_and_draft_exist(self):
        self.assertEqual(sr.missing_input_guide({'manual_sources': [{'source_id': 'a'}], 'draft': '본문'}), '')

    def test_quoted_menu_and_button_names_exist_in_the_app(self):
        code = ''.join((ROOT / name).read_text(encoding='utf-8') for name in ('app.py', 'simple_review.py'))
        quoted = set()
        for text in (sr.NO_SOURCE_STEPS, sr.NO_DRAFT_STEPS, sr.NO_SOURCE_ROW):
            quoted |= set(re.findall(r'"([^"]+)"', text))
        menus = {name for name in quoted if re.match(r'\d\. ', name)}
        self.assertEqual(menus, {PAGES['sources'], PAGES['draft']})
        for name in quoted - menus:
            with self.subTest(name=name):
                self.assertIn("'" + name + "'", code)  # 실제 버튼·제목 문자열로 존재
        self.assertNotIn('자료 수집에서 원문을 등록하세요', code)  # 옛 메뉴 이름


class FlowTests(unittest.TestCase):
    def block_network(self):
        real_connect = socket.socket.connect

        def local_only(sock, address):
            # Windows의 asyncio는 화면을 띄울 때 PC 내부(127.0.0.1) 소켓 쌍을 쓴다. 외부 연결만 막는다.
            if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
                return real_connect(sock, address)
            raise AssertionError('network access attempted')

        def refuse(*args, **kwargs):
            raise AssertionError('network access attempted')
        self.enterContext(patch('socket.socket.connect', local_only))
        self.enterContext(patch('socket.getaddrinfo', refuse))

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.post = patch('gemini_operating.post_gemini').start()
        self.addCleanup(patch.stopall)
        self.block_network()
        self.app = AppTest.from_string(app_source(Path(folder.name), routed=True), default_timeout=60)
        self.app.session_state['topic'] = '청년 지원 사업 안내'
        self.app.run()
        self.assertFalse(self.app.exception)

    def go(self, page):
        self.app.sidebar.radio(key='workspace_page').set_value(page).run()
        self.assertFalse(self.app.exception)

    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def labels(self):
        return [b.label for b in self.app.button]

    def edit_boxes(self):
        return [w for w in self.app.text_area if w.label == '고칠 문장']

    def warnings(self):
        return [w.value for w in self.app.warning]

    def register_source(self):
        self.go('sources')
        next(w for w in self.app.text_input if w.label == '자료 제목').set_value('청년 지원 사업 공고')
        next(w for w in self.app.text_input if w.label == '발행기관 또는 출처').set_value('가상 기관')
        next(w for w in self.app.text_area if w.label == '원문 텍스트').set_value(SOURCE_TEXT)
        self.click('자료 등록')
        self.assertEqual(len(self.app.session_state['manual_sources']), 1)

    def make_draft(self):
        self.go('draft')
        self.click('예시 원고 생성')
        self.assertTrue(self.app.session_state['draft'].strip())

    def open_review_and_relink(self):
        self.go('final_simple')
        self.click('근거 다시 연결')

    def test_external_connections_stay_blocked(self):
        with socket.socket() as sock, self.assertRaisesRegex(AssertionError, 'network access attempted'):
            sock.connect(('192.0.2.1', 443))

    def test_draft_without_source_shows_steps_and_no_edit_boxes(self):
        self.make_draft()
        self.go('final_simple')
        self.assertIn(sr.NO_SOURCE_STEPS, self.warnings())
        self.click('근거 다시 연결')
        warnings = self.warnings()
        self.assertIn(sr.NO_SOURCE_STEPS, warnings)
        self.assertIn(sr.NO_SOURCE_ROW, warnings)  # 문장마다 새 메뉴 이름으로 안내
        self.assertEqual(self.edit_boxes(), [])
        self.assertNotIn('일치', self.labels())
        self.post.assert_not_called()

    def test_registering_a_source_afterwards_brings_back_the_edit_boxes(self):
        self.make_draft()
        self.register_source()
        self.open_review_and_relink()
        self.assertNotIn(sr.NO_SOURCE_STEPS, self.warnings())
        self.assertNotIn(sr.NO_SOURCE_ROW, self.warnings())
        self.assertTrue(self.edit_boxes())
        self.post.assert_not_called()

    def test_source_first_flow_edits_a_sentence_and_keeps_history(self):
        self.register_source()
        self.make_draft()
        self.open_review_and_relink()
        self.assertNotIn(sr.NO_SOURCE_STEPS, self.warnings())
        self.assertIn('일치', self.labels())
        box = self.edit_boxes()[0]
        box.set_value(box.value.rstrip('.') + ' 고쳤습니다.')
        self.click('수정 저장')
        self.assertEqual(len(self.app.session_state['draft_revision_history']), 1)
        notice = next(s.value for s in self.app.success if '수정 이력에 남겼습니다' in s.value)
        self.assertRegex(notice, r'^\d+번 문장을 고치고')
        self.post.assert_not_called()


if __name__ == '__main__':
    unittest.main()
