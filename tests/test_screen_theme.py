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


class StepBarTests(unittest.TestCase):
    def test_marks_done_current_and_waiting_steps(self):
        state = {'topic': '청년 지원', 'manual_sources': [{'id': 1}], 'draft': ''}
        text = step_bar.badges(state, 'draft', None)
        self.assertIn(':green-badge[✓ 1. 주제]', text)
        self.assertIn(':green-badge[✓ 2. 자료]', text)
        self.assertIn(':blue-badge[▶ 3. 원고 · 지금 화면]', text)
        self.assertIn(':gray-badge[4. 검수]', text)
        self.assertIn(':green-badge[✓ 4. 검수]', step_bar.badges(state, 'draft', 'approved'))
        self.assertIn(':gray-badge[4. 검수]', step_bar.badges(state, 'draft', 'hold'))

    def test_app_shows_bar_for_open_step_and_follows_menu(self):
        with TemporaryDirectory() as tmp:
            app = AppTest.from_string(app_source(Path(tmp), routed=True, advanced=False)).run()
            self.assertFalse(app.exception)
            bar = [item.value for item in app.markdown if '-badge[' in item.value]
            self.assertEqual(len(bar), 1)
            self.assertIn('▶ 1. 주제 · 지금 화면', bar[0])
            app.sidebar.radio(key=PAGE).set_value('sources').run()
            self.assertFalse(app.exception)
            bar = [item.value for item in app.markdown if '-badge[' in item.value]
            self.assertIn('▶ 2. 자료 · 지금 화면', bar[0])


if __name__ == '__main__':
    unittest.main()
