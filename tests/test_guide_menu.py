"""Basic menu, advanced switch, user guide and next-step buttons (default menu, no advanced preset)."""
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
import guide_ui
from workspace_ui import ADVANCED, ADVANCED_PAGES, BASIC_PAGES, PAGE, PAGES, go_to

ROOT = Path(__file__).resolve().parents[1]


class GuideMenuTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = AppTest.from_string(app_source(self.root, routed=True, advanced=False)).run()
        self.state = self.app.session_state
        self.assertFalse(self.app.exception)

    def menu(self):
        return self.app.sidebar.radio(key=PAGE)

    def click(self, label):
        next(item for item in self.app.button if item.label == label).click().run()
        self.assertFalse(self.app.exception)

    def files(self):
        return sorted(str(path.relative_to(self.root)) for path in self.root.rglob('*') if path.is_file())

    def test_default_menu_shows_five_steps_and_opens_on_topic(self):
        self.assertEqual(self.menu().options, [PAGES[page] for page in BASIC_PAGES])
        self.assertEqual(self.menu().value, 'home')
        self.assertEqual(self.menu().options[0], '0. 사용설명서')
        self.assertFalse(self.app.sidebar.toggle(key=ADVANCED).value)

    def test_guide_screen_has_no_external_or_file_effects(self):
        before = self.files()
        with (
            patch('gemini_operating.post_gemini') as generate,
            patch('research.get_search_provider') as search,
            patch('gemini_operating.quota_status') as quota,
            patch('blogger_ui.BloggerConnection.connect') as connect,
        ):
            self.menu().set_value('guide').run()
            self.assertFalse(self.app.exception)
            for call in (generate, search, quota, connect):
                call.assert_not_called()
        self.assertEqual(self.files(), before)
        labels = {item.label for item in self.app.button}
        expected = {PAGES[page] + ' 화면으로' for page, _, _ in guide_ui.STEPS}
        self.assertEqual(labels, expected | {'다음 단계: 1. 주제 정하기 →'})
        self.click('2. 자료 모으기 화면으로')
        self.assertEqual(self.state[PAGE], 'sources')

    def test_next_step_buttons_walk_the_basic_steps(self):
        self.menu().set_value('guide').run()
        for target in ('home', 'sources', 'draft', 'final_simple'):
            self.click('다음 단계: ' + PAGES[target] + ' →')
            self.assertEqual(self.state[PAGE], target)
            self.assertEqual(self.menu().value, target)
        self.assertFalse(any(item.label.startswith('다음 단계:') for item in self.app.button))
        self.assertFalse(self.state[ADVANCED])

    def test_advanced_switch_adds_screens_and_hiding_it_returns_to_step_one(self):
        self.app.sidebar.toggle(key=ADVANCED).set_value(True).run()
        self.assertEqual(self.menu().options, [PAGES[page] for page in BASIC_PAGES + ADVANCED_PAGES])
        self.menu().set_value('facts').run()
        self.assertIn('원고 재검증', [item.label for item in self.app.button])
        self.app.sidebar.toggle(key=ADVANCED).set_value(False).run()
        self.assertFalse(self.app.exception)
        self.assertEqual(self.state[PAGE], 'home')
        self.assertEqual(self.menu().options, [PAGES[page] for page in BASIC_PAGES])

    def test_route_to_a_hidden_screen_turns_the_advanced_menu_on(self):
        state = {PAGE: 'home'}
        go_to(state, 'facts')
        self.assertEqual((state[PAGE], state[ADVANCED]), ('facts', True))
        app = AppTest.from_string(app_source(self.root, routed=True, advanced=False))
        app.session_state[PAGE] = 'final'
        app.run()
        self.assertFalse(app.exception)
        self.assertTrue(app.sidebar.toggle(key=ADVANCED).value)
        self.assertEqual(app.sidebar.radio(key=PAGE).value, 'final')

    def test_every_quoted_button_name_in_the_guide_exists_in_the_app(self):
        code = ''.join((ROOT / name).read_text(encoding='utf-8')
                       for name in ('app.py', 'simple_review.py', 'subscription_review.py', 'assisted_review.py',
                                    'workspace_ui.py'))
        lines = [line for _, _, rows in guide_ui.STEPS for line in rows] + list(guide_ui.TROUBLE)
        quoted = {name for line in lines for name in re.findall(r'"([^"]+)"', line)}
        self.assertTrue(quoted)
        for name in quoted - {'블로그 주제', '참고자료'}:
            with self.subTest(name=name):
                self.assertIn(name, code)

    def help_boxes(self):
        return [box for box in self.app.expander if box.label.startswith(guide_ui.HELP_LABEL)]

    def test_each_step_screen_has_one_folded_help_box_matching_the_guide(self):
        for page, title, lines in guide_ui.STEPS:
            with self.subTest(page=page):
                self.menu().set_value(page).run()
                self.assertFalse(self.app.exception)
                boxes = self.help_boxes()
                self.assertEqual([box.label for box in boxes], [f'{guide_ui.HELP_LABEL} ({title})'])
                self.assertFalse(boxes[0].proto.expanded)
                text = ' '.join(item.value for item in boxes[0].markdown)
                for line in lines:
                    self.assertIn(line, text)
                self.assertIn('0. 사용설명서', ' '.join(item.value for item in boxes[0].caption))

    def test_guide_and_advanced_screens_have_no_step_help_box(self):
        self.menu().set_value('guide').run()
        self.assertEqual(self.help_boxes(), [])
        self.app.sidebar.toggle(key=ADVANCED).set_value(True).run()
        self.menu().set_value('facts').run()
        self.assertFalse(self.app.exception)
        self.assertEqual(self.help_boxes(), [])


if __name__ == '__main__':
    unittest.main()
