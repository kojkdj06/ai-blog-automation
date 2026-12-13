"""4단계(간편 검수) 화면에서 문장 바로 고치기. 외부 호출 없음(소켓 차단 실행기·Mock)."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from evidence_candidates import context_revision
import inline_edit
import simple_review as sr
from test_simplify_2d import make_state

MARK = '[자료 ID: c0bc083b-0ffe-4b41-9503-99dee9f524c9]'


class MarkerTests(unittest.TestCase):
    def test_tail_marker_is_hidden_and_put_back_before_the_period(self):
        original = '공무원이 직접 만든 서비스입니다 ' + MARK + '.'
        shown, marks = inline_edit.editable(original)
        self.assertEqual(shown, '공무원이 직접 만든 서비스입니다.')
        self.assertEqual(marks, (MARK,))
        self.assertEqual(inline_edit.rebuild(original, '공무원이 만든 서비스입니다.'),
                         '공무원이 만든 서비스입니다 ' + MARK + '.')
        self.assertEqual(inline_edit.rebuild(original, '공무원이 만든 서비스'),
                         '공무원이 만든 서비스 ' + MARK)

    def test_several_tail_markers_stay_together(self):
        two = MARK + '[자료 ID: other]'
        original = '두 자료가 같은 내용을 말합니다 ' + two + '.'
        self.assertEqual(inline_edit.rebuild(original, '두 자료가 같은 내용입니다.'),
                         '두 자료가 같은 내용입니다 ' + two + '.')

    def test_rejects_typed_marker_empty_and_newline(self):
        original = '서비스입니다 ' + MARK + '.'
        for typed, message in ((MARK + ' 서비스입니다.', inline_edit.NO_MARKER_TYPING), ('  ', inline_edit.EMPTY),
                               ('첫 줄입니다.\n둘째 줄입니다.', inline_edit.NO_NEWLINE)):
            with self.assertRaises(ValueError) as caught:
                inline_edit.rebuild(original, typed)
            self.assertEqual(str(caught.exception), message)

    def test_middle_marker_must_stay_unchanged(self):
        original = '앞 내용 ' + MARK + ' 뒤 내용입니다.'
        shown, marks = inline_edit.editable(original)
        self.assertEqual(shown, original)
        self.assertEqual(marks, (MARK,))
        self.assertEqual(inline_edit.rebuild(original, '앞 ' + MARK + ' 뒤입니다.'), '앞 ' + MARK + ' 뒤입니다.')
        with self.assertRaises(ValueError):
            inline_edit.rebuild(original, '앞 내용 뒤 내용입니다.')

    def test_sentence_without_marker_is_plain(self):
        self.assertEqual(inline_edit.editable('해설 문장입니다.'), ('해설 문장입니다.', ()))
        self.assertEqual(inline_edit.rebuild('해설 문장입니다.', '고친 해설입니다.'), '고친 해설입니다.')


class InlineEditPageTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.post = patch('openai_review.post_response').start()
        self.addCleanup(patch.stopall)
        self.app = AppTest.from_string(app_source(Path(self.folder.name), routed=True), default_timeout=30)
        for key, value in make_state().items():
            self.app.session_state[key] = value
        self.app.run()
        self.app.sidebar.radio(key='workspace_page').set_value('final_simple').run()
        self.assertFalse(self.app.exception)

    def state(self, key, default=None):
        try:
            return self.app.session_state[key]
        except KeyError:
            return default

    def edit_boxes(self):
        return [w for w in self.app.text_area if w.label == '고칠 문장']

    def save(self, index, value):
        self.edit_boxes()[index].set_value(value)
        [b for b in self.app.button if b.label == '수정 저장'][index].click().run()
        self.assertFalse(self.app.exception)

    def test_edit_records_history_relinks_locally_and_restarts_review(self):
        first = sr.fact_rows(make_state())[0]['sentence']
        linked_before = len(self.state('evidence_candidates')['selections'])
        self.assertTrue(linked_before)
        next(b for b in self.app.button if b.label == '일치').click().run()
        self.assertEqual(len(self.state(sr.STATE)['rows']), 1)
        box = self.edit_boxes()[0]
        self.assertNotIn('[자료 ID:', box.value)
        typed = box.value.rstrip('.') + ' 고쳤습니다.'
        self.save(0, typed)
        history = self.state('draft_revision_history')
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['before_sentence'], first['text'])
        draft = self.state('draft')
        self.assertIn(inline_edit.rebuild(first['text'], typed), draft)
        self.assertEqual(draft.count('[자료 ID:'), make_state()['draft'].count('[자료 ID:'))  # 인용 표기 보존
        book = self.state('evidence_candidates')
        state = make_state(draft)
        self.assertEqual(book['context_revision'],
                         context_revision(draft, state['manual_sources'], state['draft_title']))
        self.assertTrue(book.get('auto_links'))  # 자동 연결도 다시 함
        self.assertIsNotNone(self.state('semantic_review'))  # 로컬 점검(4A)도 다시 함
        self.assertFalse(self.state(sr.STATE, {}).get('rows'))  # 판정은 처음부터
        self.assertTrue(any('고치고 수정 이력에 남겼습니다' in s.value for s in self.app.success))
        self.assertTrue(any(e.label.endswith('방금 고친 문장') for e in self.app.expander))
        finish = next(b for b in self.app.button if b.label == '최종 검수 완료')
        self.assertTrue(finish.disabled)
        self.post.assert_not_called()

    def test_rejected_input_changes_nothing(self):
        draft = self.state('draft')
        self.save(0, '앞 ' + MARK + ' 표기를 직접 넣었습니다.')
        self.assertTrue(any(inline_edit.NO_MARKER_TYPING in e.value for e in self.app.error))
        self.assertEqual(self.state('draft'), draft)
        self.assertEqual(self.state('draft_revision_history', []), [])

    def test_stale_links_offer_local_relink_button(self):
        self.app.session_state['draft'] = self.state('draft') + '\n추가 문장입니다.'
        self.app.run()
        self.assertFalse(self.app.exception)
        self.assertEqual(self.edit_boxes(), [])
        relink = next(b for b in self.app.button if b.label == '근거 다시 연결')
        relink.click().run()
        self.assertFalse(self.app.exception)
        book = self.state('evidence_candidates')
        self.assertIsNotNone(book)
        self.assertTrue(book.get('auto_links'))
        self.assertTrue(self.edit_boxes())
        self.post.assert_not_called()


if __name__ == '__main__':
    unittest.main()
