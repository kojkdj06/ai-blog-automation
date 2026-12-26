"""Autosave to the work's own file: nothing is lost when the app just closes, nothing is overwritten by mistake.

A fresh AppTest is the app after it was closed: no session survives, only files do."""
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.runtime.scriptrunner_utils.exceptions import StopException
from streamlit.testing.v1 import AppTest

from app_test_support import app_source, saved_work_fixture
from recovery import RecoveryStore
from storage import WorkFileChanged, atomic_write, digest, read_work_json, replace_work
import work_autosave

RESUME, LOAD, REVERT = '이어서 하기', '불러오기', '이전 상태로 되돌리기'
NEW_SAVE, SAVE = '새 작업 저장', '기존 작업 변경사항 저장'
store = work_autosave.store


def cut_off_after_writing(*args, **kwargs):
    """Streamlit ends a run at its next session access when the person already clicked something else."""
    store(*args, **kwargs)
    raise StopException()


class ScreenCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.root / 'data'
        self.app = self.start()

    def start(self):
        app = AppTest.from_string(app_source(self.root), default_timeout=30).run()
        self.assertFalse(app.exception)
        return app

    def click(self, label, app=None):
        app = app or self.app
        next(b for b in app.button if b.label == label).click().run()
        self.assertFalse(app.exception)

    def type(self, key, value, app=None):
        app = app or self.app
        (app.text_input if key in ('topic', 'draft_title') else app.text_area)(key=key).set_value(value).run()
        self.assertFalse(app.exception)

    def files(self):
        return sorted(self.data.glob('*.json'))

    def copies(self, path):
        return sorted((self.data / 'private/autosave-previous' / path.stem).glob('*.json'))

    def seed(self):
        """A file a person saved earlier, opened in a new session."""
        name, content = saved_work_fixture()
        self.data.mkdir(exist_ok=True)
        path = self.data / name
        path.write_bytes(content)
        self.app = self.start()
        self.click(LOAD)
        return path, content

    def texts(self, kind, app=None):
        return [item.value for item in getattr(app or self.app, kind)]


class NothingLostTests(ScreenCase):
    def test_new_work_is_there_after_the_app_just_closed(self):
        self.assertFalse(self.data.exists() and self.files())  # an untouched screen creates nothing
        self.type('topic', '가상 주제')
        path, = self.files()
        self.type('references', '가상 메모')
        self.click('예시 원고 생성')
        self.type('draft', self.app.text_area(key='draft').value + ' 덧붙인 문장.')
        draft, work_id = self.app.text_area(key='draft').value, self.app.session_state['active_work_id']
        self.assertTrue(any(text.startswith('자동 저장됨 · ') and path.name in text for text in self.texts('caption')))
        self.assertEqual(self.files(), [path])
        self.assertEqual(read_work_json(path)['work_id'], work_id)

        later = self.start()
        self.assertTrue(any('마지막 작업 · 가상 주제' in text for text in self.texts('text', later)))
        self.click(RESUME, later)
        self.assertEqual(later.text_input(key='topic').value, '가상 주제')
        self.assertEqual(later.text_area(key='references').value, '가상 메모')
        self.assertEqual(later.text_area(key='draft').value, draft)
        self.assertEqual(later.session_state['active_work_id'], work_id)
        self.assertFalse(any(b.label == RESUME for b in later.button))
        self.assertFalse(any('복구' in text for text in self.texts('warning', later)))

    def test_an_opened_work_is_saved_to_the_same_file(self):
        path, content = self.seed()
        original = json.loads(content)
        self.type('draft', '고친 원고입니다.')
        self.assertEqual(self.files(), [path])
        saved = read_work_json(path)
        self.assertEqual(saved['원고'], '고친 원고입니다.')
        self.assertEqual([saved[key] for key in ('work_id', '저장한 날짜와 시간')],
                         [original[key] for key in ('work_id', '저장한 날짜와 시간')])
        self.type('draft', '한 번 더 고친 원고입니다.')
        self.assertEqual(read_work_json(path)['원고'], '한 번 더 고친 원고입니다.')
        self.assertEqual([copy.read_bytes() for copy in self.copies(path)], [content])  # as it was opened, once

    def test_resume_offers_the_work_changed_last_not_the_newest_name(self):
        path, _ = self.seed()
        (self.data / 'z_다른 작업.json').write_text(json.dumps(
            {'블로그 주제': '다른 작업', '참고자료': '', '저장한 날짜와 시간': '2026-01-01'}), encoding='utf-8')
        os.utime(self.data / 'z_다른 작업.json', (1, 1))
        later = self.start()
        self.click(RESUME, later)
        self.assertEqual(later.session_state['editing_work'][0], path.name)

    def test_the_automatic_file_holds_exactly_what_the_save_button_writes(self):
        def check():
            path = self.data / self.app.session_state['editing_work'][0]
            automatic = read_work_json(path)
            self.click(SAVE)
            self.assertFalse(self.app.error)
            self.assertEqual(read_work_json(path), automatic)

        self.type('topic', '가상 주제')
        check()
        self.click('예시 원고 생성')
        check()
        self.click('원고 재검증')
        check()
        self.app.checkbox(key='approval').check().run()
        self.assertTrue(read_work_json(self.files()[0])['v0.2']['approval'])
        check()
        self.type('draft', '승인 뒤에 고친 원고입니다.')
        self.assertFalse(read_work_json(self.files()[0])['v0.2']['approval'])
        check()

    def test_a_failed_write_is_told_and_done_on_the_next_run(self):
        path, content = self.seed()
        with patch('storage.os.replace', side_effect=PermissionError('가상 잠금')):
            self.type('draft', '고친 원고입니다.')
            self.assertTrue(any('자동 저장을 못 하고 있습니다: 가상 잠금' in text for text in self.texts('error')))
        self.assertEqual(path.read_bytes(), content)
        self.assertEqual(self.app.text_area(key='draft').value, '고친 원고입니다.')
        self.assertFalse(list(self.data.rglob('*.tmp')))
        self.app.run()
        self.assertFalse(self.app.error)
        self.assertEqual(read_work_json(path)['원고'], '고친 원고입니다.')

    def test_a_new_work_falls_back_to_a_recovery_snapshot_and_the_snapshot_leaves_when_the_file_is_written(self):
        recovery = RecoveryStore(self.root)
        with patch('storage.os.rename', side_effect=PermissionError('가상 잠금')):
            self.type('draft', '파일로 못 쓴 원고입니다.')
        self.assertEqual(self.files(), [])
        snapshot, = recovery.discover().candidates
        self.assertEqual(recovery.load(snapshot.work_id).work['원고'], '파일로 못 쓴 원고입니다.')
        self.type('draft', '이제 파일로 쓴 원고입니다.')
        path, = self.files()
        self.assertEqual(read_work_json(path)['원고'], '이제 파일로 쓴 원고입니다.')
        self.assertEqual(recovery.discover().candidates, ())


class NothingOverwrittenTests(ScreenCase):
    def test_opening_and_looking_around_does_not_touch_the_file(self):
        path, content = self.seed()
        legacy = self.data / 'legacy.json'
        legacy.write_text(json.dumps({'블로그 주제': '옛 주제', '참고자료': '옛 자료', '저장한 날짜와 시간': 'old'},
                                     ensure_ascii=False), encoding='utf-8')
        before = legacy.read_bytes()
        self.app.run()
        self.app.selectbox(key='selected_file').select('legacy.json').run()
        self.click(LOAD)
        self.app.run()
        self.assertEqual((path.read_bytes(), legacy.read_bytes()), (content, before))
        self.assertEqual(self.files(), sorted((path, legacy)))
        self.assertFalse((self.data / 'private/autosave-previous').exists())
        self.type('references', '옛 파일에 덧붙임')  # a file without a work ID is still the same work
        self.assertEqual(read_work_json(legacy)['참고자료'], '옛 파일에 덧붙임')
        self.assertEqual(self.files(), sorted((path, legacy)))

    def test_an_emptied_draft_goes_to_a_new_file(self):
        path, content = self.seed()
        self.type('draft', '')
        self.assertEqual(path.read_bytes(), content)
        other, = set(self.files()) - {path}
        self.assertTrue(any('원고가 비어 있어서 ' + path.name in text for text in self.texts('warning')))
        self.assertNotEqual(read_work_json(other)['work_id'], read_work_json(path)['work_id'])
        self.type('draft', '새로 쓴 원고입니다.')
        self.assertEqual(path.read_bytes(), content)
        self.assertEqual(read_work_json(other)['원고'], '새로 쓴 원고입니다.')
        self.assertEqual(len(self.files()), 2)
        self.assertEqual(self.app.session_state['selected_file'], other.name)

    def test_a_file_changed_missing_or_broken_elsewhere_is_left_alone(self):
        for name, change in (('changed', lambda path: path.write_bytes(path.read_bytes() + b' ')),
                             ('missing', lambda path: path.unlink()),
                             ('broken', lambda path: path.write_text('{깨진 파일', encoding='utf-8'))):
            with self.subTest(name):
                self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
                self.data = self.root / 'data'
                path, _ = self.seed()
                change(path)
                before = path.read_bytes() if path.exists() else None
                self.type('draft', '내 편집입니다.')
                self.app.run()
                self.assertEqual(path.read_bytes() if path.exists() else None, before)
                other, = set(self.files()) - {path}
                self.assertEqual(read_work_json(other)['원고'], '내 편집입니다.')
                self.assertTrue(any(path.name + ' 파일은 그대로 두고' in text for text in self.texts('warning')))

    def test_two_windows_on_one_file_keep_both_edits(self):
        path, _ = self.seed()
        other = self.start()
        self.click(LOAD, other)
        self.type('draft', '첫 번째 창의 편집')
        self.type('draft', '두 번째 창의 편집', other)
        self.type('draft', '첫 번째 창에서 계속')
        self.type('draft', '두 번째 창에서 계속', other)
        self.assertEqual(read_work_json(path)['원고'], '첫 번째 창에서 계속')
        separate, = set(self.files()) - {path}
        self.assertEqual(read_work_json(separate)['원고'], '두 번째 창에서 계속')

    def test_no_copy_no_overwrite(self):
        path, content = self.seed()
        with patch('storage._keep_copy', side_effect=PermissionError('가상 사본 실패')):
            self.type('draft', '고친 원고입니다.')
        self.assertEqual(path.read_bytes(), content)
        self.assertTrue(any('가상 사본 실패' in text for text in self.texts('error')))

    def test_loading_another_file_does_not_write_the_first_work_into_it(self):
        path, _ = self.seed()
        self.type('draft', '첫 작업의 원고')
        target = self.data / 'other.json'
        atomic_write(target, {'블로그 주제': '둘째 작업', '참고자료': '', '저장한 날짜와 시간': '2026-01-01',
                              '원고': '둘째 작업의 원고'})
        self.app.run()
        self.app.selectbox(key='selected_file').select('other.json').run()  # choosing alone does not switch
        self.type('draft', '첫 작업의 원고를 이어서 씀')
        self.assertEqual(read_work_json(target)['원고'], '둘째 작업의 원고')
        self.app.selectbox(key='selected_file').select('other.json').run()
        self.click(LOAD)
        self.type('draft', '둘째 작업을 고침')
        self.assertEqual(read_work_json(path)['원고'], '첫 작업의 원고를 이어서 씀')
        self.assertEqual(read_work_json(target)['원고'], '둘째 작업을 고침')


    def test_what_was_typed_right_before_loading_another_file_is_saved_first(self):
        path, _ = self.seed()
        target = self.data / 'other.json'
        atomic_write(target, {'블로그 주제': '둘째 작업', '참고자료': '', '저장한 날짜와 시간': '2026-01-01'})
        before = target.read_bytes()
        self.app.run()
        self.app.selectbox(key='selected_file').select('other.json').run()
        self.app.text_area(key='references').set_value('불러오기 직전에 쓴 메모')
        self.click(LOAD)
        self.assertEqual(read_work_json(path)['참고자료'], '불러오기 직전에 쓴 메모')
        self.assertEqual(self.app.text_input(key='topic').value, '둘째 작업')
        self.assertEqual(target.read_bytes(), before)


class CutOffRunTests(ScreenCase):
    """The file was written, the run ended before the session heard of it."""

    def type_and_cut_off(self, value):
        shown = self.app._tree  # the browser keeps showing (and sending) what the last whole run drew
        with patch('work_autosave.store', side_effect=cut_off_after_writing) as wrote:
            self.type('draft', value)
        wrote.assert_called_once()
        self.app._tree = shown

    def test_the_next_run_knows_its_own_file(self):
        path, content = self.seed()
        self.type_and_cut_off('쓰고 나서 끊긴 원고')
        self.assertEqual(read_work_json(path)['원고'], '쓰고 나서 끊긴 원고')
        self.assertNotEqual(self.app.session_state['editing_work'][4], digest(path))
        self.type('draft', '이어서 쓴 원고')
        self.assertEqual(self.files(), [path])
        self.assertEqual(read_work_json(path)['원고'], '이어서 쓴 원고')
        self.assertFalse(any('그대로 두고' in text for text in self.texts('warning')))

    def test_a_new_file_and_a_separate_file_are_not_created_twice(self):
        self.type_and_cut_off('첫 원고')
        first, = self.files()
        self.app.run()
        self.assertEqual(self.files(), [first])
        self.assertEqual(self.app.session_state['editing_work'][0], first.name)
        self.type('references', '가상 메모')
        self.type_and_cut_off('')
        self.type('draft', '비운 뒤 새로 쓴 원고')
        self.assertEqual(len(self.files()), 2)
        self.assertEqual(read_work_json(first)['원고'], '첫 원고')
        self.assertEqual(read_work_json(self.files()[1])['원고'], '비운 뒤 새로 쓴 원고')

    def test_someone_elses_change_after_our_write_is_not_taken_for_ours(self):
        path, _ = self.seed()
        self.type_and_cut_off('쓰고 나서 끊긴 원고')
        theirs = dict(read_work_json(path), 원고='다른 창의 원고')
        atomic_write(path, theirs)
        self.type('draft', '이어서 쓴 원고')
        self.assertEqual(read_work_json(path)['원고'], '다른 창의 원고')
        separate, = set(self.files()) - {path}
        self.assertEqual(read_work_json(separate)['원고'], '이어서 쓴 원고')

    def test_an_older_run_does_not_write_after_a_newer_one(self):
        path, _ = self.seed()
        slot = work_autosave.Autosave()
        now = datetime.now()
        turn, older = slot.turn, dict(read_work_json(path), 원고='늦게 도착한 옛 원고')
        newer = dict(older, 원고='새 원고')
        self.assertTrue(store(slot, turn, path, newer, 's', 'w', now, expected=digest(path)))
        self.assertFalse(store(slot, turn, path, older, 's', 'w', now, expected=digest(path)))
        self.assertEqual(read_work_json(path)['원고'], '새 원고')


class ButtonAndTopicTests(ScreenCase):
    def test_the_save_button_confirms_the_automatic_file_then_makes_copies(self):
        self.type('draft', '가상 원고')
        first, = self.files()
        self.click(NEW_SAVE)
        self.assertEqual(self.files(), [first])
        self.assertTrue(any(first.name in text for text in self.texts('success')))
        self.click(NEW_SAVE)
        self.assertEqual(len(self.files()), 2)
        self.assertNotEqual(self.app.session_state['editing_work'][0], first.name)

    def test_reverting_brings_back_the_opened_state_and_can_be_undone(self):
        path, content = self.seed()
        opened = json.loads(content)['원고']
        self.assertFalse(any(b.label == REVERT for b in self.app.button))
        self.type('draft', '마음에 안 드는 편집')
        self.click(REVERT)
        self.assertEqual(self.app.text_area(key='draft').value, opened)
        self.assertEqual(read_work_json(path)['원고'], opened)
        self.click(REVERT)
        self.assertEqual(self.app.text_area(key='draft').value, '마음에 안 드는 편집')
        self.assertEqual(read_work_json(path)['원고'], '마음에 안 드는 편집')
        self.assertEqual(self.files(), [path])

    def test_a_topic_change_waits_and_starts_a_file_of_its_own(self):
        path, content = self.seed()
        self.type('topic', '전혀 다른 주제')
        self.assertEqual(path.read_bytes(), content)
        self.assertTrue(any('자동 저장 잠시 멈춤' in text for text in self.texts('caption')))
        self.click('기존 작업 저장 후 새 작업 시작')
        self.assertEqual(path.read_bytes(), content)
        second, = set(self.files()) - {path}  # no extra copy of the old work
        self.assertEqual(read_work_json(second)['블로그 주제'], '전혀 다른 주제')
        self.assertEqual(read_work_json(second)['원고'], '')

    def test_changing_the_topic_of_the_same_work_stays_in_its_file(self):
        path, content = self.seed()
        self.type('topic', '고친 주제')
        self.click('동일 작업의 주제 수정')
        self.assertEqual(self.files(), [path])
        self.assertEqual(read_work_json(path)['블로그 주제'], '고친 주제')
        self.assertEqual([copy.read_bytes() for copy in self.copies(path)], [content])


class FileTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder / 'work.json'
        self.work = {'블로그 주제': '가상 주제', '원고': '원본', '참고자료': '', '저장한 날짜와 시간': '2026-12-26'}
        atomic_write(self.path, self.work)
        self.before = self.path.read_bytes()
        self.copy = self.folder / 'private/autosave-previous/work/20261226_100000_000000.json'

    def test_a_changed_file_gets_no_copy_and_no_write(self):
        with self.assertRaises(WorkFileChanged):
            replace_work(self.path, dict(self.work, 원고='새 원고'), '0' * 64, copy_path=self.copy)
        self.assertEqual(self.path.read_bytes(), self.before)
        self.assertFalse(self.copy.exists())

    def test_a_copy_is_never_replaced(self):
        replace_work(self.path, dict(self.work, 원고='둘째'), digest(self.path), copy_path=self.copy)
        self.assertEqual(self.copy.read_bytes(), self.before)
        with self.assertRaises(FileExistsError):
            replace_work(self.path, dict(self.work, 원고='셋째'), digest(self.path), copy_path=self.copy)
        self.assertEqual(self.copy.read_bytes(), self.before)
        self.assertEqual(read_work_json(self.path)['원고'], '둘째')
        self.assertFalse(list(self.folder.rglob('*.tmp')))

    def test_a_check_failing_on_the_finished_temporary_file_keeps_the_original(self):
        def refuse(temp):
            self.assertEqual(read_work_json(temp)['원고'], '새 원고')
            raise ValueError('디스크에 기록된 작업이 저장한 내용과 다릅니다.')

        with self.assertRaises(ValueError):
            replace_work(self.path, dict(self.work, 원고='새 원고'), digest(self.path), before_commit=refuse)
        self.assertEqual(self.path.read_bytes(), self.before)
        self.assertFalse(list(self.folder.glob('*.tmp')))


if __name__ == '__main__':
    unittest.main()
