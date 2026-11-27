"""Exercise the archive across work files, session reload, and crash recovery."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

from streamlit.runtime.scriptrunner_utils.exceptions import StopException
from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from recovery import RecoveryError, RecoveryStore
from recovery_restore import restore_incomplete
from semantic_records import append_record, SemanticRecordError, UnsupportedSemanticRecordError
from storage import AI_REVIEW_RECORDS, atomic_write, read_work_json
import test_semantic_records as record_tests
import test_semantic_session as session_tests
from test_recovery_discovery import seed
from test_semantic_review import envelope, response_data


class RecordFileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / 'work.json'
        fixture = record_tests.RecordTests()
        fixture.setUp()
        self.bundle = append_record(None, fixture.record)
        self.work = {'블로그 주제': '가상 주제', '참고자료': '', '저장한 날짜와 시간': record_tests.CREATED,
                     '원고': '', 'work_id': str(uuid.uuid4()), 'v0.2': {}}

    def test_legacy_file_and_record_round_trip(self):
        atomic_write(self.path, self.work)
        self.assertNotIn(AI_REVIEW_RECORDS, read_work_json(self.path)['v0.2'])
        self.work['v0.2'][AI_REVIEW_RECORDS] = self.bundle
        atomic_write(self.path, self.work)
        self.assertEqual(read_work_json(self.path), self.work)

    def test_bad_hash_and_unsupported_record_leave_existing_files_intact(self):
        existing = deepcopy(self.work)
        existing['v0.2'][AI_REVIEW_RECORDS] = self.bundle
        atomic_write(self.path, existing)
        store = RecoveryStore(self.root)
        snapshot = store.save(existing, expected_sha256=None)
        snapshot_path = store.path_for(existing['work_id'])
        manual_before, recovery_before = self.path.read_bytes(), snapshot_path.read_bytes()
        for field, value, failure in (('record_sha256', '0' * 64, SemanticRecordError),
                                      ('version', 2, UnsupportedSemanticRecordError)):
            invalid = deepcopy(existing)
            invalid['v0.2'][AI_REVIEW_RECORDS]['records'][0][field] = value
            with self.subTest(field=field):
                with self.assertRaises(failure):
                    atomic_write(self.path, invalid)
                with self.assertRaises(RecoveryError):
                    store.save(invalid, expected_sha256=snapshot.sha256)
                self.assertEqual(self.path.read_bytes(), manual_before)
                self.assertEqual(snapshot_path.read_bytes(), recovery_before)

                external = self.root / 'external.json'
                external.write_text(json.dumps(invalid), encoding='utf-8')
                with self.assertRaises(failure):
                    read_work_json(external)

    def test_read_rejects_nested_duplicate_keys_and_oversize_before_parse(self):
        self.path.write_bytes(b'{"v0.2":{"ai_review_records":{"version":1,"version":2,"records":[]}}}')
        with self.assertRaisesRegex(ValueError, '중복 키'):
            read_work_json(self.path)
        with patch('storage.json.loads', side_effect=AssertionError('oversized file must not be parsed')):
            with self.assertRaisesRegex(ValueError, '크기 제한'):
                read_work_json(self.path, max_bytes=1)

    def test_serialized_size_and_failed_replace_preserve_record_file(self):
        atomic_write(self.path, self.work)
        before = self.path.read_bytes()
        self.work['v0.2'][AI_REVIEW_RECORDS] = self.bundle
        with self.assertRaisesRegex(ValueError, '크기 제한'):
            atomic_write(self.path, self.work, max_bytes=len(before))
        with patch('storage.os.replace', side_effect=OSError('synthetic failure')):
            with self.assertRaises(OSError):
                atomic_write(self.path, self.work)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.glob('.draft_*.tmp')), [])


class RecordUITests(unittest.TestCase):
    setUp = session_tests.ReviewUITests.setUp
    click = session_tests.ReviewUITests.click
    preview = session_tests.ReviewUITests.preview

    def archive(self):
        self.preview()
        key = 'semantic_consent_' + self.app.session_state['semantic_consent_epoch']
        self.app.checkbox(key=key).check().run()
        prepared = self.app.session_state['semantic_preview']
        with patch('openai_review.post_response', return_value=envelope(response_data(prepared))) as post:
            self.click('AI 의미 대조 실행')
            post.assert_called_once()
        self.assertNotIn(AI_REVIEW_RECORDS, self.app.session_state._state.filtered_state)
        with patch('openai_review.post_response') as post:
            self.click('이 결과를 사람이 확인함 (승인 아님)')
            self.assertNotIn(AI_REVIEW_RECORDS, self.app.session_state._state.filtered_state)
            self.click('확인한 AI 검토 결과를 과거 기록으로 추가')
            post.assert_not_called()
        records = self.app.session_state[AI_REVIEW_RECORDS]
        self.assertEqual(len(records['records']), 1)
        button = next(b for b in self.app.button if b.label == '확인한 AI 검토 결과를 과거 기록으로 추가')
        self.assertTrue(button.disabled)
        self.assertTrue(any('파일에 보관하려면 1단계에서' in item.value and '자동 저장은 복구용' in item.value
                            for item in self.app.caption))
        return deepcopy(records)

    def test_explicit_record_save_fresh_load_view_and_stale_input(self):
        records = self.archive()
        self.click('새 작업 저장')
        path, = (self.root / 'data').glob('*.json')
        self.assertEqual(read_work_json(path)['v0.2'][AI_REVIEW_RECORDS], records)

        with patch('openai_review.post_response') as post:
            self.app = AppTest.from_string(app_source(self.root)).run()
            self.app.selectbox(key='selected_file').select(path.name).run()
            self.click('불러오기')
            self.assertEqual(self.app.session_state[AI_REVIEW_RECORDS], records)
            for key in ('semantic_result', 'semantic_ack_revision', 'semantic_consent_revision',
                        'semantic_attempt', 'blogger_approved'):
                self.assertNotIn(key, self.app.session_state._state.filtered_state)
            approval_before = self.app.session_state['approval']
            self.app.checkbox(key='show_ai_review_records').check().run()
            self.assertTrue(any('현재 원고·등록 자료 버전이 일치' in item.value
                                and '웹 원본 재확인과 사실 검증은 수행하지 않았습니다' in item.value
                                for item in self.app.info))
            self.assertTrue(any('당시 사용자 확인 시각' in item.value for item in self.app.text))
            self.assertEqual(self.app.session_state['approval'], approval_before)
            self.app.text_area(key='draft').set_value('재검토가 필요한 수정 원고.').run()
            self.assertTrue(any('현재 원고·자료와의 일치' in item.value for item in self.app.warning))
            self.assertEqual(self.app.session_state[AI_REVIEW_RECORDS], records)
            post.assert_not_called()

    def test_recovery_preserves_records_under_new_id_and_never_revives_grants(self):
        from streamlit.runtime.state.session_state_proxy import SessionStateProxy

        previous = self.archive()
        original_id = self.app.session_state['active_work_id']
        store = RecoveryStore(self.root)
        autosave_id = self.app.session_state['recovery_contexts'].active.recovery_work_id
        self.assertEqual(store.load(autosave_id).work['v0.2'][AI_REVIEW_RECORDS], previous)
        fixture = record_tests.RecordTests()
        fixture.setUp()
        records = append_record(None, fixture.record)
        snapshot = seed(self.root)
        snapshot.work['v0.2'][AI_REVIEW_RECORDS] = records
        saved = store.save(snapshot.work, expected_sha256=snapshot.sha256)
        path = store.path_for(saved.work['work_id'])
        before = path.read_bytes()
        self.click('복구 후보 다시 확인')
        self.app.session_state['recovery_candidate_selection'] = saved.work['work_id']
        self.app.run()
        self.app.session_state['semantic_consent_revision'] = 'old consent'
        self.app.session_state['blogger_approved'] = 'old Blogger approval'

        setter = SessionStateProxy.__setitem__
        def interrupt(proxy, key, value):
            if key == AI_REVIEW_RECORDS and value == records:
                setter(proxy, key, value)
                raise StopException()
            return setter(proxy, key, value)

        with patch('openai_review.post_response') as post:
            with patch.object(SessionStateProxy, '__setitem__', interrupt):
                self.click('선택한 후보를 새 미저장 작업으로 복구')
            self.assertTrue(restore_incomplete(self.app.session_state))
            self.app.run()
            self.assertFalse(restore_incomplete(self.app.session_state))
            self.assertEqual(self.app.session_state[AI_REVIEW_RECORDS], previous)
            self.assertEqual(self.app.session_state['active_work_id'], original_id)
            self.assertNotIn('semantic_consent_revision', self.app.session_state._state.filtered_state)
            self.assertNotIn('blogger_approved', self.app.session_state._state.filtered_state)
            self.assertEqual(path.read_bytes(), before)
            self.click('선택한 후보를 새 미저장 작업으로 복구')
            self.app.checkbox(key='show_ai_review_records').check().run()
            post.assert_not_called()
        self.assertNotIn(self.app.session_state['active_work_id'], (original_id, saved.work['work_id']))
        self.assertEqual(self.app.session_state[AI_REVIEW_RECORDS], records)
        for key in ('semantic_consent_revision', 'semantic_attempt', 'semantic_ack_revision', 'blogger_approved'):
            self.assertNotIn(key, self.app.session_state._state.filtered_state)
        self.assertFalse(self.app.session_state['publication_ready'])
        self.assertEqual(path.read_bytes(), before)


class RecordActionTests(unittest.TestCase):
    setUp = session_tests.SessionTests.setUp
    select = session_tests.SessionTests.select
    consent = session_tests.SessionTests.consent
    fake_response = session_tests.SessionTests.fake_response

    def test_archive_rejects_missing_unconfirmed_and_stale_results(self):
        action = session_tests.ss.action
        self.consent()
        token = self.state['semantic_preview']['request_revision']
        with patch('openai_review.post_response', side_effect=self.fake_response) as post:
            action(self.state, self.root, 'archive', token)
            post.assert_not_called()
            self.assertNotIn(AI_REVIEW_RECORDS, self.state)
            action(self.state, self.root, 'execute')
            action(self.state, self.root, 'archive', token)
            self.assertNotIn(AI_REVIEW_RECORDS, self.state)
            action(self.state, self.root, 'ack', token)
            archive_id = self.state['semantic_ack_record_id']
            self.state['manual_sources'][0]['publisher'] = '변경 기관'
            action(self.state, self.root, 'archive', archive_id)
            self.assertNotIn(AI_REVIEW_RECORDS, self.state)
            post.assert_called_once()
