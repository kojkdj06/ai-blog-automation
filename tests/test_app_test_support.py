import tempfile
from pathlib import Path
import unittest

from app_test_support import app_source, prepared_app, _source_text


class AppPreparationTests(unittest.TestCase):
    def test_only_immutable_source_is_cached_and_roots_are_distinct(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            self.assertIs(_source_text(), _source_text())
            self.assertNotEqual(app_source(first), app_source(second))
            self.assertIn('Path(' + repr(first) + ')', app_source(first))
            self.assertNotIn('Path(' + repr(second) + ')', app_source(first))

    def test_fresh_sessions_never_share_mutable_state(self):
        source = 'import streamlit as st\nst.text_input("topic", key="topic")'
        first = prepared_app(source, topic='first')
        second = prepared_app(source, topic='second')
        first.session_state['topic'] = 'changed'
        self.assertIsNot(first.session_state, second.session_state)
        self.assertEqual(second.session_state['topic'], 'second')
        self.assertEqual(second.text_input(key='topic').value, 'second')
        self.assertFalse(first.exception)
        self.assertFalse(second.exception)

    def test_approval_and_mutable_fixture_injection_are_rejected(self):
        for values in ({'approval': True}, {'topic': []}, {'editing_work': 'fake'}, {'checked': 'fake'}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                prepared_app('pass', **values)


if __name__ == '__main__':
    unittest.main()
