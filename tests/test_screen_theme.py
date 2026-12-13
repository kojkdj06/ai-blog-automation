"""Screen appearance: theme file holds colors only, and the step bar is display-only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
import unittest

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
import step_bar
from workspace_ui import PAGE

ROOT = Path(__file__).resolve().parents[1]


class ThemeFileTests(unittest.TestCase):
    def test_config_only_changes_appearance(self):
        config = tomllib.loads((ROOT / '.streamlit' / 'config.toml').read_text(encoding='utf-8'))
        # Server address, port and network rules must stay in the launcher, not in this file.
        self.assertEqual(set(config), {'theme', 'client'})
        self.assertEqual(config['client'], {'toolbarMode': 'minimal'})
        self.assertNotIn('font', config['theme'])  # no external font download


def _bar(app):
    return [item.proto.body for item in app.get('html') if 'class="aib-steps"' in item.proto.body]


class StepBarTests(unittest.TestCase):
    def test_marks_done_current_and_waiting_steps(self):
        state = {'topic': '청년 지원', 'manual_sources': [{'id': 1}], 'draft': ''}
        text = step_bar.markup(state, 'draft', None)
        self.assertIn('aib-step done" data-step="home"', text)
        self.assertIn('aib-step done" data-step="sources"', text)
        self.assertIn('aib-step current" data-step="draft"', text)
        self.assertIn('aib-step todo" data-step="final_simple"', text)
        self.assertIn('aib-step done" data-step="final_simple"', step_bar.markup(state, 'draft', 'approved'))
        self.assertIn('aib-step todo" data-step="final_simple"', step_bar.markup(state, 'draft', 'hold'))

    def test_app_shows_bar_for_open_step_and_follows_menu(self):
        with TemporaryDirectory() as tmp:
            app = AppTest.from_string(app_source(Path(tmp), routed=True, advanced=False)).run()
            self.assertFalse(app.exception)
            bar = _bar(app)
            self.assertEqual(len(bar), 1)
            self.assertIn('current" data-step="home"', bar[0])
            app.sidebar.radio(key=PAGE).set_value('sources').run()
            self.assertFalse(app.exception)
            self.assertIn('current" data-step="sources"', _bar(app)[0])


class NoTranslateTests(unittest.TestCase):
    # Browser auto-translation changed screen words ("일치" -> "요소") because the page said lang="en".
    def test_every_screen_marks_page_korean_and_not_translatable(self):
        with TemporaryDirectory() as tmp:
            app = AppTest.from_string(app_source(Path(tmp), routed=True, advanced=False)).run()
            self.assertFalse(app.exception)
            scripts = [item.proto for item in app.get('html') if '<script>' in item.proto.body]
            self.assertEqual(len(scripts), 1)
            self.assertTrue(scripts[0].unsafe_allow_javascript)
            for marker in ('"lang", "ko"', '"translate", "no"', 'notranslate'):
                self.assertIn(marker, scripts[0].body)


if __name__ == '__main__':
    unittest.main()
