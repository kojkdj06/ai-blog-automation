"""Synthetic snapshots only; no app import, real work, keys, ledger or network."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import recovery
from recovery import RecoveryConflict, RecoveryError, RecoveryLimitError, RecoverySaveUncertain, RecoveryStore
from document_state import new_book, evidence_status, search_results
from draft_revisions import edit_sentence
from evidence_candidates import build_candidates
from manual_sources import make_source, revision as manual_revision
from research import search_for_app
from search_types import from_legacy_mock, to_legacy_mock
from storage import validate_work
from validator import evaluate_sources, validate


WORK_ID = '00000000-0000-4000-8000-000000000001'
OTHER_ID = '00000000-0000-4000-8000-000000000002'


def fake_work(work_id=WORK_ID):
    draft = '가상 원고입니다.'
    book = new_book([], work_id)
    flags = evidence_status(book)
    return {
        '블로그 주제': '가상 작업', '참고자료': '가상 참고자료',
        '저장한 날짜와 시간': '2026-11-12T09:00:00+09:00',
        '원고': draft, 'work_id': work_id,
        'v0.2': dict(schema_version='0.2.2', mock=True, draft_title='가상 제목',
                     draft_body=draft, draft_revision_history=[], manual_sources=[],
                     manual_sources_revision='', manual_checked_revision='',
                     evidence_candidates=build_candidates(draft, [], '가상 제목'),
                     document_states=book, evidence_revision=flags['evidence_revision'],
                     evidence_review_required=True, evidence_verification_status='insufficient',
                     publication_ready=False, common_search_results=[], sources=[],
                     source_evaluations=[], verification=[], checked=None, improvements=[],
                     approval=False, draft_version='synthetic-version', approved_version='',
                     revalidation_needed=True),
    }


def with_draft(work, draft):
    result = deepcopy(work)
    result['원고'] = draft
    result['v0.2']['draft_body'] = draft
    result['v0.2']['evidence_candidates'] = build_candidates(draft, [], result['v0.2']['draft_title'])
    return result


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name)
        self.store = RecoveryStore(self.project)
        self.work = fake_work()

    def save(self, work=None, token=None):
        return self.store.save(self.work if work is None else work, expected_sha256=token)

    def test_lazy_initialization_and_canonical_uuid_paths(self):
        self.assertIsNone(self.store.load(WORK_ID))
        self.assertFalse((self.project / 'data').exists())
        self.assertEqual(self.store.path_for(WORK_ID),
                         self.project / 'data/private/recovery' / (WORK_ID + '.json'))
        for bad in ('../escape', '', WORK_ID.replace('-', ''), WORK_ID.upper().replace('0001', 'ABCD'), None, 1):
            with self.subTest(work_id=bad), self.assertRaises(RecoveryError):
                self.store.load(bad)
        bad = deepcopy(self.work)
        bad['work_id'] = '../escape'
        with self.assertRaises(RecoveryError):
            self.save(bad)
        self.assertFalse((self.project / 'data').exists())

    def test_roundtrip_keeps_coherent_work_and_verifiable_snapshot(self):
        original = deepcopy(self.work)
        first = self.save()
        loaded = RecoveryStore(self.project).load(WORK_ID)
        self.assertTrue(first.changed)
        self.assertFalse(loaded.changed)
        self.assertEqual(loaded.work, original)
        self.assertEqual(self.work, original)
        self.assertEqual(first.sha256, loaded.sha256)
        payload = json.loads(self.store.path_for(WORK_ID).read_bytes())
        token = payload['_recovery'].pop('sha256')
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':'), allow_nan=False).encode('utf-8')
        self.assertEqual(hashlib.sha256(encoded).hexdigest(), token)
        validate_work(loaded.work)

    def test_revision_history_verification_and_approval_are_preserved_without_restoring(self):
        work = deepcopy(self.work)
        book = work['v0.2']['evidence_candidates']
        after, entry = edit_sentence(work['원고'], book['sentences'][0],
                                     '사용자가 수정한 가상 문장입니다.', book['context_revision'])
        work = with_draft(work, after)
        meta = work['v0.2']
        meta['draft_revision_history'] = [entry]
        meta['verification'] = [dict(claim=after, error_type='uncovered', status='insufficient',
                                     reason='가상 검증 결과', source_ids=[])]
        meta['improvements'] = deepcopy(meta['verification'])
        meta['checked'] = [work['블로그 주제'], work['참고자료'], after, meta['draft_title'], []]
        meta['approval'] = True
        meta['approved_version'] = meta['draft_version']
        self.save(work)
        loaded = self.store.load(WORK_ID).work
        self.assertEqual(loaded, work)
        self.assertEqual(loaded['work_id'], WORK_ID)
        self.assertFalse(loaded['v0.2']['publication_ready'])

    def test_manual_sources_search_documents_and_review_context_roundtrip(self):
        work = deepcopy(self.work)
        meta = work['v0.2']
        meta['manual_sources'] = [make_source('가상 사업', '가상 기관', text='가상 사업 지원금은 50만원입니다.')]
        meta['manual_sources_revision'] = manual_revision(meta['manual_sources'])
        meta['manual_checked_revision'] = meta['manual_sources_revision']
        meta['mock'] = False
        meta['sources'] = search_for_app('가상 주제')
        meta['source_evaluations'] = evaluate_sources(meta['sources'])
        meta['verification'] = validate(work['원고'], meta['sources'])
        meta['improvements'] = [r for r in meta['verification'] if r['status'] != 'verified']
        meta['checked'] = [work['블로그 주제'], work['참고자료'], work['원고'], meta['draft_title'], meta['sources']]
        meta['evidence_candidates'] = build_candidates(work['원고'], meta['manual_sources'], meta['draft_title'], method='lexical_v5')
        meta['document_states'] = new_book(search_results(meta['sources'], []), WORK_ID)
        meta['evidence_revision'] = evidence_status(meta['document_states'])['evidence_revision']
        self.save(work)
        self.assertEqual(self.store.load(WORK_ID).work, work)
        changed = deepcopy(work)
        changed['v0.2']['verification'][0]['api_key'] = 'FAKE-KEY'
        with self.assertRaises(RecoveryError):
            self.save(changed, self.store.load(WORK_ID).sha256)

    def test_unchanged_content_skips_write_and_keeps_saved_time(self):
        first = self.save()
        before = self.store.path_for(WORK_ID).read_bytes()
        with patch('recovery.atomic_write', side_effect=AssertionError('must not write')):
            second = self.save(token=first.sha256)
        self.assertFalse(second.changed)
        self.assertEqual(second.saved_at, first.saved_at)
        self.assertEqual(second.sha256, first.sha256)
        self.assertEqual(self.store.path_for(WORK_ID).read_bytes(), before)

    def test_one_json_per_work_and_independent_work_ids(self):
        first = self.save()
        changed = with_draft(self.work, '두 번째 가상 원고입니다.')
        second = self.save(changed, first.sha256)
        self.assertNotEqual(first.sha256, second.sha256)
        self.assertEqual(self.store.load(WORK_ID).work, changed)
        self.assertEqual(len(list(self.store.root.glob('*.json'))), 1)
        self.save(fake_work(OTHER_ID))
        self.assertEqual(len(list(self.store.root.glob('*.json'))), 2)
        self.assertFalse(list(self.store.root.glob('*.tmp')))

    def test_review_and_approval_changes_are_not_mistaken_for_unchanged_draft(self):
        first = self.save()
        work = deepcopy(self.work)
        work['v0.2']['approval'] = True
        work['v0.2']['approved_version'] = work['v0.2']['draft_version']
        second = self.save(work, first.sha256)
        self.assertTrue(second.changed)
        work['v0.2']['verification'] = [dict(claim=work['원고'], error_type='uncovered',
                                           status='insufficient', reason='추가 검토', source_ids=[])]
        self.assertTrue(self.save(work, second.sha256).changed)

    def test_stale_and_missing_tokens_never_overwrite_even_identical_content(self):
        first = self.save()
        second = self.save(with_draft(self.work, '새 가상 원고입니다.'), first.sha256)
        before = self.store.path_for(WORK_ID).read_bytes()
        for token in (None, first.sha256):
            with self.subTest(token=token), self.assertRaises(RecoveryConflict):
                self.save(second.work, token)
        self.assertEqual(self.store.path_for(WORK_ID).read_bytes(), before)
        for bad in ('bad', '', True):
            with self.subTest(token=bad), self.assertRaises(RecoveryError):
                self.save(token=bad)

    def test_only_allowed_fields_are_copied_without_reading_environment_or_ledger(self):
        self.work['api_key'] = 'FAKE-KEY-NOT-A-CREDENTIAL'
        self.work['ledger'] = object()
        self.work['v0.2']['secret'] = 'FAKE-SECRET'
        self.work['v0.2']['usage_ledger'] = object()
        self.save()
        body = self.store.path_for(WORK_ID).read_text(encoding='utf-8')
        self.assertNotIn('FAKE-KEY', body)
        self.assertNotIn('FAKE-SECRET', body)
        self.assertNotIn('ledger', body)
        self.assertNotIn('api_key', self.store.load(WORK_ID).work)

    def test_unrestricted_nested_search_metadata_is_rejected(self):
        for metadata in ({'summary': '가상 요약', 'api_key': 'FAKE-KEY'},
                         {'summary': {'api_key': 'FAKE-KEY'}}):
            work = deepcopy(self.work)
            work['v0.2']['common_search_results'] = [dict(
                source_id='synthetic', title='가상 검색', provider='tavily',
                original_access_status='not_fetched', metadata=metadata)]
            work['v0.2'].pop('document_states')
            work['v0.2'].pop('evidence_revision')
            with self.subTest(metadata=metadata), self.assertRaises(RecoveryError):
                self.save(work)
        self.assertFalse((self.project / 'data').exists())

    def test_nested_legacy_search_result_is_rejected_in_sources_and_checked(self):
        raw = search_for_app('가상 주제')[0]
        raw.pop('search_result')
        raw['search_result'] = {'api_key': 'FAKE-NESTED-KEY',
                                'ledger': {'reserved': 123, 'path': 'FAKE-LEDGER.sqlite3'}}
        attack = to_legacy_mock(from_legacy_mock(raw))
        for route in ('sources', 'checked'):
            with self.subTest(route=route):
                store = RecoveryStore(self.project / route)
                first = store.save(self.work, expected_sha256=None)
                before = store.path_for(WORK_ID).read_bytes()
                work = deepcopy(self.work)
                meta = work['v0.2']
                meta.pop('document_states')
                meta.pop('evidence_revision')
                if route == 'sources':
                    meta['sources'] = [attack]
                else:
                    meta['checked'] = [work['블로그 주제'], work['참고자료'], work['원고'],
                                       meta['draft_title'], [attack]]
                # Demonstrate the adapter/manual validator accepts this shape;
                # the new recovery boundary must reject it before any write.
                validate_work(work)
                with self.assertRaises(RecoveryError):
                    store.save(work, expected_sha256=first.sha256)
                body = store.path_for(WORK_ID).read_bytes()
                self.assertEqual(body, before)
                self.assertNotIn(b'FAKE-NESTED-KEY', body)
                self.assertNotIn(b'FAKE-LEDGER', body)
                self.assertEqual(store.load(WORK_ID).sha256, first.sha256)

    def test_load_rejects_nested_legacy_even_with_a_matching_checksum(self):
        self.save()
        path = self.store.path_for(WORK_ID)
        payload = json.loads(path.read_bytes())
        raw = search_for_app('가상 주제')[0]
        raw.pop('search_result')
        raw['search_result'] = {'api_key': 'FAKE-NESTED-KEY', 'ledger': {'used': 1}}
        payload['v0.2']['sources'] = [to_legacy_mock(from_legacy_mock(raw))]
        payload['v0.2'].pop('document_states')
        payload['v0.2'].pop('evidence_revision')
        payload['_recovery'].pop('sha256')
        token = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                          separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        payload['_recovery']['sha256'] = token
        path.write_text(json.dumps(payload), encoding='utf-8')
        with self.assertRaises(RecoveryError):
            self.store.load(WORK_ID)

    def test_invalid_work_and_mismatched_draft_fail_before_writing(self):
        for mutate in (lambda w: w.pop('원고'),
                       lambda w: w['v0.2'].update(publication_ready=True),
                       lambda w: w['v0.2'].update(mock={'api_key': 'FAKE-KEY'}),
                       lambda w: w['v0.2'].update(draft_body='다른 원고'),
                       lambda w: w['v0.2'].update(draft_revision_history=[{}])):
            work = deepcopy(self.work)
            mutate(work)
            with self.assertRaises(RecoveryError):
                self.save(work)
        self.assertFalse((self.project / 'data').exists())

    def test_malformed_json_and_unknown_format_fail_closed_without_overwrite(self):
        self.save()
        path = self.store.path_for(WORK_ID)
        payload = json.loads(path.read_bytes())
        variants = [b'{broken', b'[]', b'\xff', b'{"x":1,"x":2}', b'{"x":NaN}']
        for version in (2, True, '1'):
            changed = deepcopy(payload)
            changed['_recovery']['format_version'] = version
            variants.append(json.dumps(changed).encode())
        for raw in variants:
            with self.subTest(raw=raw[:20]):
                path.write_bytes(raw)
                with self.assertRaises(RecoveryError):
                    self.store.load(WORK_ID)
                with self.assertRaises(RecoveryError):
                    self.save()
                self.assertEqual(path.read_bytes(), raw)

    def test_content_header_checksum_identity_and_unknown_fields_detect_tampering(self):
        self.save()
        path = self.store.path_for(WORK_ID)
        original = json.loads(path.read_bytes())
        mutations = [lambda p: p.update(unexpected_field='unexpected'),
                     lambda p: p.update(work_id=OTHER_ID),
                     lambda p: p.update(api_key='FAKE-KEY'),
                     lambda p: p['_recovery'].update(saved_at='2026-11-13T00:00:00+00:00'),
                     lambda p: p['_recovery'].update(saved_at='2026-11-13'),
                     lambda p: p['_recovery'].update(sha256='0' * 64),
                     lambda p: p['v0.2'].update(draft_version='changed')]
        for mutate in mutations:
            payload = deepcopy(original)
            mutate(payload)
            path.write_text(json.dumps(payload), encoding='utf-8')
            with self.assertRaises(RecoveryError):
                self.store.load(WORK_ID)
        payload = deepcopy(original)
        payload['원고'] = '변조된 가상 원고입니다.'
        payload['v0.2']['draft_body'] = payload['원고']
        payload['v0.2']['evidence_candidates'] = None
        path.write_text(json.dumps(payload), encoding='utf-8')
        with self.assertRaises(RecoveryError):
            self.store.load(WORK_ID)

    def test_write_fsync_and_replace_failures_preserve_previous_snapshot(self):
        first = self.save()
        path = self.store.path_for(WORK_ID)
        before = path.read_bytes()
        for target in ('storage.json.dump', 'storage.os.fsync', 'storage.os.replace'):
            with self.subTest(target=target), patch(target, side_effect=OSError('simulated')):
                with self.assertRaises(RecoveryError):
                    self.save(with_draft(self.work, '저장 실패 시험입니다.'), first.sha256)
            self.assertEqual(path.read_bytes(), before)
            self.assertFalse(list(self.store.root.glob('*.tmp')))
            self.assertEqual(self.store.load(WORK_ID).sha256, first.sha256)
        self.assertTrue(self.save(with_draft(self.work, '재시도 성공입니다.'), first.sha256).changed)

    def test_unlock_failure_after_commit_returns_verified_new_token(self):
        first = self.save()
        work = with_draft(self.work, '잠금 해제 오류 후 확인할 가상 원고입니다.')
        with patch('recovery._unlock_fd', side_effect=OSError('simulated unlock failure')):
            result = self.save(work, first.sha256)
        self.assertTrue(result.changed)
        self.assertTrue(result.cleanup_warning)
        self.assertEqual(result.work, work)
        self.assertNotEqual(result.sha256, first.sha256)
        self.assertEqual(self.store.load(WORK_ID).sha256, result.sha256)
        with self.assertRaises(RecoveryConflict):
            self.save(work, first.sha256)
        self.assertFalse(self.save(work, result.sha256).changed)

    def test_first_save_unlock_failure_is_confirmed_and_returns_success(self):
        with patch('recovery._unlock_fd', side_effect=OSError('simulated unlock failure')):
            result = self.save()
        self.assertTrue(result.changed)
        self.assertTrue(result.cleanup_warning)
        self.assertEqual(self.store.load(WORK_ID).sha256, result.sha256)

    def test_noop_unlock_failure_reports_unchanged_verified_result(self):
        first = self.save()
        before = self.store.path_for(WORK_ID).read_bytes()
        with patch('recovery._unlock_fd', side_effect=OSError('simulated unlock failure')), \
                patch('recovery.atomic_write', side_effect=AssertionError('must not write')):
            result = self.save(token=first.sha256)
        self.assertFalse(result.changed)
        self.assertTrue(result.cleanup_warning)
        self.assertEqual(result.sha256, first.sha256)
        self.assertEqual(self.store.path_for(WORK_ID).read_bytes(), before)

    def test_precommit_error_is_not_masked_or_reported_as_success_by_unlock_failure(self):
        first = self.save()
        before = self.store.path_for(WORK_ID).read_bytes()
        with patch('recovery._unlock_fd', side_effect=OSError('simulated unlock failure')), \
                patch('storage.os.replace', side_effect=OSError('simulated replace failure')):
            with self.assertRaises(RecoveryError) as caught:
                self.save(with_draft(self.work, '저장되지 않을 가상 원고입니다.'), first.sha256)
        self.assertNotIsInstance(caught.exception, RecoverySaveUncertain)
        self.assertIn('not committed', str(caught.exception))
        self.assertEqual(self.store.path_for(WORK_ID).read_bytes(), before)

    def test_unverifiable_postcommit_result_has_explicit_uncertain_contract(self):
        first = self.save()
        with patch('recovery._unlock_fd', side_effect=OSError('simulated unlock failure')), \
                patch.object(self.store, '_read', side_effect=[first, OSError('read unavailable')]):
            with self.assertRaises(RecoverySaveUncertain) as caught:
                self.save(with_draft(self.work, '결과 확인 불가 가상 원고입니다.'), first.sha256)
        self.assertIn('reload', str(caught.exception))
        self.assertEqual(self.store.load(WORK_ID).sha256, caught.exception.attempted_sha256)
        self.assertNotEqual(caught.exception.attempted_sha256, first.sha256)

    def test_different_snapshot_during_confirmation_is_uncertain_not_success(self):
        first = self.save()
        other = RecoveryStore(self.project / 'other').save(
            with_draft(self.work, '다른 저장자의 가상 원고입니다.'), expected_sha256=None)
        with patch('recovery._unlock_fd', side_effect=OSError('simulated unlock failure')), \
                patch.object(self.store, '_read', side_effect=[first, other]):
            with self.assertRaises(RecoverySaveUncertain):
                self.save(with_draft(self.work, '자신의 가상 원고입니다.'), first.sha256)

    def test_conflict_is_preserved_when_unlock_also_fails(self):
        first = self.save()
        with patch('recovery._unlock_fd', side_effect=OSError('simulated unlock failure')):
            with self.assertRaises(RecoveryConflict):
                self.save(token=None)
        self.assertEqual(self.store.load(WORK_ID).sha256, first.sha256)

    def test_orphan_temporary_file_is_not_loaded_or_promoted(self):
        self.store.root.mkdir(parents=True)
        orphan = self.store.root / '.draft_orphan.tmp'
        orphan.write_bytes(b'{partial')
        self.assertIsNone(self.store.load(WORK_ID))
        self.assertEqual(orphan.read_bytes(), b'{partial')
        self.save()
        self.assertEqual(orphan.read_bytes(), b'{partial')

    def test_same_process_thread_lock_conflict_and_release(self):
        self.save()
        errors = []
        with self.store._locked(WORK_ID):
            def attempt():
                try:
                    RecoveryStore(self.project).load(WORK_ID)
                except RecoveryConflict:
                    errors.append('busy')
            thread = threading.Thread(target=attempt)
            thread.start()
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, ['busy'])
        self.assertIsNotNone(self.store.load(WORK_ID))

    def child_command(self, code, *args):
        project = Path(__file__).resolve().parents[1]
        bootstrap = f'import sys; sys.path.insert(0, {str(project)!r})\n'
        # The Windows venv executable is a redirector. These fixtures only use
        # the standard library and project source, so spawn the worker directly.
        executable = sys._base_executable if os.name == 'nt' else sys.executable
        return [executable, '-B', '-c', bootstrap + code, str(self.project), *args]

    def test_other_process_cannot_acquire_held_lock(self):
        self.save()
        code = ('import sys; from recovery import RecoveryStore, RecoveryConflict\n'
                'try: RecoveryStore(sys.argv[1]).load(sys.argv[2])\n'
                'except RecoveryConflict: sys.exit(3)\n'
                'sys.exit(0)\n')
        with self.store._locked(WORK_ID):
            child = subprocess.run(self.child_command(code, WORK_ID),
                                   capture_output=True, timeout=10)
        self.assertEqual(child.returncode, 3, child.stderr.decode())
        self.assertIsNotNone(self.store.load(WORK_ID))

    def test_two_process_writers_with_same_token_have_exactly_one_winner(self):
        first = self.save()
        code = ('import json,sys; from recovery import RecoveryStore, RecoveryConflict\n'
                'work=json.loads(sys.stdin.readline())\n'
                'try: RecoveryStore(sys.argv[1]).save(work,expected_sha256=sys.argv[2])\n'
                'except RecoveryConflict: sys.exit(3)\n')
        children = []
        try:
            for text in ('가상 경쟁 원고 A입니다.', '가상 경쟁 원고 B입니다.'):
                child = subprocess.Popen(self.child_command(code, first.sha256),
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                children.append(child)
                child.stdin.write((json.dumps(with_draft(self.work, text)) + '\n').encode())
                child.stdin.flush()
            results = [child.communicate(timeout=10) for child in children]
            self.assertEqual(sorted(child.returncode for child in children), [0, 3], results)
            self.assertIn(self.store.load(WORK_ID).work['원고'],
                          ('가상 경쟁 원고 A입니다.', '가상 경쟁 원고 B입니다.'))
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.communicate(timeout=10)

    def test_os_releases_lock_after_forced_child_termination(self):
        first = self.save()
        code = ('import sys; from recovery import RecoveryStore\n'
                'with RecoveryStore(sys.argv[1])._locked(sys.argv[2]):\n'
                ' print("ready",flush=True)\n'
                ' sys.stdin.readline()\n')
        child = subprocess.Popen(self.child_command(code, WORK_ID),
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        ready = queue.Queue()
        reader = threading.Thread(target=lambda: ready.put(child.stdout.readline()), daemon=True)
        reader.start()
        try:
            self.assertEqual(ready.get(timeout=10).strip(), b'ready')
            with self.assertRaises(RecoveryConflict):
                self.store.load(WORK_ID)
        finally:
            child.kill()
            child.communicate(timeout=10)
            reader.join(timeout=5)
        self.assertEqual(self.store.load(WORK_ID).sha256, first.sha256)
        self.assertTrue(self.save(with_draft(self.work, '중단 후 재시도입니다.'), first.sha256).changed)

    def test_forced_termination_before_replace_keeps_last_complete_snapshot(self):
        first = self.save()
        path = self.store.path_for(WORK_ID)
        before = path.read_bytes()
        code = ('import json,os,sys,storage; from recovery import RecoveryStore\n'
                'work=json.loads(sys.stdin.readline())\n'
                'def stop_before_replace(temp, destination):\n'
                ' print(f"ready {os.getpid()}",flush=True)\n'
                ' sys.stdin.readline()\n'
                ' raise OSError("never publish")\n'
                'storage.os.replace=stop_before_replace\n'
                'RecoveryStore(sys.argv[1]).save(work,expected_sha256=sys.argv[2])\n')
        child = subprocess.Popen(self.child_command(code, first.sha256),
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        ready = queue.Queue()
        reader = threading.Thread(target=lambda: ready.put(child.stdout.readline()), daemon=True)
        reader.start()
        try:
            child.stdin.write((json.dumps(with_draft(self.work, '완료되지 않은 가상 원고입니다.')) + '\n').encode())
            child.stdin.flush()
            self.assertEqual(ready.get(timeout=10).strip(), f'ready {child.pid}'.encode('ascii'))
            staged = list(self.store.root.glob('*.tmp'))
            self.assertEqual(len(staged), 1)
        finally:
            if child.poll() is None:
                child.kill()
            # Wait for termination before communicate closes stdin. EOF could
            # otherwise let the worker unwind and remove the temporary file.
            child.wait(timeout=10)
            reader.join(timeout=5)
            child.communicate(timeout=10)
        self.assertNotEqual(child.returncode, 0)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.store.load(WORK_ID).sha256, first.sha256)
        self.assertEqual(len(list(self.store.root.glob('*.json'))), 1)
        self.assertEqual(list(self.store.root.glob('*.tmp')), staged)
        self.assertTrue(self.save(with_draft(self.work, '재시도 가상 원고입니다.'), first.sha256).changed)

    def test_windows_backend_uses_nonblocking_one_byte_lock_and_unlock(self):
        fake = Mock(LK_NBLCK=2, LK_UNLCK=0)
        with tempfile.TemporaryFile() as file, patch('recovery._WINDOWS', True), patch.dict(sys.modules, {'msvcrt': fake}):
            file.write(b'\0')
            file.flush()
            recovery._lock_fd(file.fileno())
            self.assertEqual(file.tell(), 0)
            recovery._unlock_fd(file.fileno())
            self.assertEqual(fake.locking.call_args_list,
                             [unittest.mock.call(file.fileno(), 2, 1), unittest.mock.call(file.fileno(), 0, 1)])

    def test_symlink_and_hardlink_targets_are_rejected(self):
        self.save()
        path = self.store.path_for(WORK_ID)
        external = self.project / 'synthetic-external.json'
        external.write_bytes(b'keep')
        path.unlink()
        try:
            path.symlink_to(external)
        except OSError:
            # Unprivileged Windows may forbid symlink creation; exercise hard links below.
            pass
        else:
            with self.assertRaises(RecoveryError):
                self.save()
            path.unlink()
        import os
        os.link(external, path)
        with self.assertRaises(RecoveryError):
            self.store.load(WORK_ID)
        self.assertEqual(external.read_bytes(), b'keep')

    def test_limit_configuration_and_default(self):
        self.assertEqual(self.store.max_bytes, 16 * 1024 * 1024)
        for value in (0, -1, True, '1024'):
            with self.subTest(value=value), self.assertRaises(RecoveryLimitError):
                RecoveryStore(self.project, max_bytes=value)

    def test_oversized_file_is_rejected_before_reading_its_body(self):
        self.save()
        path = self.store.path_for(WORK_ID)
        with path.open('r+b') as file:
            file.truncate(recovery.DEFAULT_MAX_BYTES + 1)
        with patch('recovery._read_up_to', side_effect=AssertionError('must not read')):
            with self.assertRaises(RecoveryLimitError):
                self.store.load(WORK_ID)
        self.assertEqual(path.stat().st_size, recovery.DEFAULT_MAX_BYTES + 1)

    def test_growth_after_stat_is_still_read_with_a_bound(self):
        self.save()
        path = self.store.path_for(WORK_ID)
        limit = path.stat().st_size + 8
        store = RecoveryStore(self.project, max_bytes=limit)
        original = recovery._read_up_to
        def grow(file, maximum):
            with path.open('ab') as output:
                output.write(b' ' * 64)
            return original(file, maximum)
        with patch('recovery._read_up_to', side_effect=grow):
            with self.assertRaises(RecoveryLimitError):
                store.load(WORK_ID)

    def test_oversized_save_fails_before_deepcopy_and_preserves_old_snapshot(self):
        first = self.save()
        path = self.store.path_for(WORK_ID)
        before = path.read_bytes()
        store = RecoveryStore(self.project, max_bytes=len(before) + 128)
        work = with_draft(self.work, '가상 큰 원고' * (len(before) + 128))
        with patch('recovery.deepcopy', side_effect=AssertionError('must not copy')), \
                patch('recovery.atomic_write', side_effect=AssertionError('must not write')):
            with self.assertRaises(RecoveryLimitError):
                store.save(work, expected_sha256=first.sha256)
        self.assertEqual(path.read_bytes(), before)

    def test_json_escape_expansion_is_counted_before_copying(self):
        first = self.save()
        path = self.store.path_for(WORK_ID)
        before = path.read_bytes()
        limit = len(before) + 128
        work = with_draft(self.work, '\0' * (limit // 2))
        store = RecoveryStore(self.project, max_bytes=limit)
        with patch('recovery.deepcopy', side_effect=AssertionError('must not copy')):
            with self.assertRaises(RecoveryLimitError):
                store.save(work, expected_sha256=first.sha256)
        self.assertEqual(path.read_bytes(), before)

    def test_pretty_output_and_header_limit_checked_before_atomic_write(self):
        first = self.save()
        path = self.store.path_for(WORK_ID)
        before = path.read_bytes()
        # Compact JSON still fits, but the exact indented disk representation does not.
        store = RecoveryStore(self.project, max_bytes=len(before) + 10)
        work = deepcopy(self.work)
        work['참고자료'] += 'x' * 32
        with patch('recovery.atomic_write', side_effect=AssertionError('must not write')):
            with self.assertRaises(RecoveryLimitError):
                store.save(work, expected_sha256=first.sha256)
        self.assertEqual(path.read_bytes(), before)

    def test_exact_read_boundary_and_one_byte_less(self):
        self.save()
        path = self.store.path_for(WORK_ID)
        size = path.stat().st_size
        self.assertEqual(RecoveryStore(self.project, max_bytes=size).load(WORK_ID).work, self.work)
        with self.assertRaises(RecoveryLimitError):
            RecoveryStore(self.project, max_bytes=size - 1).load(WORK_ID)

    def test_complexity_limits_apply_before_copy_and_json_parsing(self):
        work = deepcopy(self.work)
        work['v0.2']['draft_revision_history'] = [{}] * 200
        with patch('recovery.MAX_JSON_NODES', 200), \
                patch('recovery.deepcopy', side_effect=AssertionError('must not copy')):
            with self.assertRaises(RecoveryLimitError):
                self.save(work)
        self.save()
        path = self.store.path_for(WORK_ID)
        for raw in (b'[' * 65 + b'0' + b']' * 65, b'[' + b'0,' * 201 + b'0]'):
            path.write_bytes(raw)
            with patch('recovery.MAX_JSON_NODES', 200), \
                    patch('recovery.json.loads', side_effect=AssertionError('must not parse')):
                with self.assertRaises(RecoveryLimitError):
                    self.store.load(WORK_ID)

    def test_default_allows_large_normal_draft_and_revision_history(self):
        work = with_draft(self.work, 'A' * 65536 + '.')
        history = []
        for number in range(10):
            book = work['v0.2']['evidence_candidates']
            after, entry = edit_sentence(work['원고'], book['sentences'][0],
                                         str(number) + work['원고'], book['context_revision'])
            history.append(entry)
            work = with_draft(work, after)
        work['v0.2']['draft_revision_history'] = history
        self.save(work)
        self.assertEqual(self.store.load(WORK_ID).work, work)

    def test_symlink_ancestor_and_lock_file_are_rejected(self):
        self.save()
        path = self.store.path_for(WORK_ID)
        before = path.read_bytes()
        external = self.project / 'synthetic-lock'
        external.write_bytes(b'keep')
        lock = path.with_suffix('.lock')
        lock.unlink()  # No operation is active; create an unsafe test fixture only.
        try:
            lock.symlink_to(external)
        except OSError:
            self.skipTest('This Windows account cannot create symlinks.')
        with self.assertRaises(RecoveryError):
            self.store.load(WORK_ID)
        self.assertEqual(external.read_bytes(), b'keep')
        self.assertEqual(path.read_bytes(), before)
        linked = self.project / 'linked-project'
        linked.symlink_to(self.project, target_is_directory=True)
        with self.assertRaises(RecoveryError):
            RecoveryStore(linked).load(WORK_ID)

    def test_lock_file_hardlink_added_between_check_and_open_is_rejected(self):
        self.save()
        path = self.store.path_for(WORK_ID)
        before = path.read_bytes()
        lock = path.with_suffix('.lock')
        original = os.open
        def opened(name, *args, **kwargs):
            fd = original(name, *args, **kwargs)
            if Path(name) == lock:
                os.link(lock, self.project / 'extra-lock-link')
            return fd
        with patch('recovery.os.open', side_effect=opened):
            with self.assertRaises(RecoveryError):
                self.store.load(WORK_ID)
        self.assertEqual(path.read_bytes(), before)

    def test_directory_replacement_during_save_aborts_before_publish(self):
        first = self.save()
        path = self.store.path_for(WORK_ID)
        before = path.read_bytes()
        original = self.store._read
        moved = self.store.root.with_name('recovery-moved')
        def swap(*args):
            snapshot = original(*args)
            try:
                self.store.root.rename(moved)
            except PermissionError:
                # Windows may itself prevent renaming a directory with an open lock.
                raise OSError('OS blocked directory replacement') from None
            self.store.root.mkdir(mode=0o700)
            return snapshot
        with patch.object(self.store, '_read', side_effect=swap), \
                patch('recovery.atomic_write', side_effect=AssertionError('must not write')):
            with self.assertRaises(RecoveryError):
                self.save(with_draft(self.work, '교체 위험 가상 원고입니다.'), first.sha256)
        if moved.exists():
            self.assertEqual((moved / path.name).read_bytes(), before)
            self.assertFalse(path.exists())
        else:
            self.assertEqual(path.read_bytes(), before)

    def test_lock_inode_replacement_during_save_aborts_before_publish(self):
        first = self.save()
        path = self.store.path_for(WORK_ID)
        before = path.read_bytes()
        original = self.store._read
        def swap(*args):
            snapshot = original(*args)
            replacement = self.project / 'replacement-lock'
            replacement.write_bytes(b'\0')
            os.replace(replacement, path.with_suffix('.lock'))
            return snapshot
        with patch.object(self.store, '_read', side_effect=swap), \
                patch('recovery.atomic_write', side_effect=AssertionError('must not write')):
            with self.assertRaises(RecoveryError):
                self.save(with_draft(self.work, '잠금 교체 위험 가상 원고입니다.'), first.sha256)
        self.assertEqual(path.read_bytes(), before)

    def test_directory_change_after_first_commit_is_uncertain_not_not_saved(self):
        original = recovery.atomic_write
        moved = self.store.root.with_name('recovery-after-commit')
        def publish_then_swap(path, payload, **options):
            original(path, payload, **options)
            try:
                self.store.root.rename(moved)
            except PermissionError:
                # A native Windows filesystem may block replacement outright.
                raise recovery._PathChangedError('OS blocked postcommit replacement') from None
            self.store.root.mkdir(mode=0o700)
        with patch('recovery.atomic_write', side_effect=publish_then_swap):
            with self.assertRaises(RecoverySaveUncertain):
                self.save()
        committed = (moved if moved.exists() else self.store.root) / (WORK_ID + '.json')
        self.assertEqual(json.loads(committed.read_bytes())['원고'], self.work['원고'])

    def test_existing_world_writable_recovery_directory_is_rejected(self):
        self.save()
        self.assertIsNotNone(self.store.load(WORK_ID))
        for path in (self.store.root, self.store.root.parent, self.project,
                     self.store.path_for(WORK_ID), self.store.path_for(WORK_ID).with_suffix('.lock')):
            with self.subTest(path=path):
                if recovery._WINDOWS:
                    # S-1-1-0 is Everyone even on a localized Windows installation.
                    subprocess.run(['icacls.exe', str(path), '/grant', '*S-1-1-0:(M)'],
                                   check=True, capture_output=True)
                    try:
                        with self.assertRaisesRegex(RecoveryError, 'Windows ACL'):
                            self.store.load(WORK_ID)
                    finally:
                        subprocess.run(['icacls.exe', str(path), '/remove:g', '*S-1-1-0'],
                                       check=True, capture_output=True)
                else:
                    mode = path.stat().st_mode & 0o777
                    path.chmod(0o777)
                    try:
                        with self.assertRaises(RecoveryError):
                            self.store.load(WORK_ID)
                    finally:
                        path.chmod(mode)
                self.assertIsNotNone(self.store.load(WORK_ID))

    def test_windows_reparse_attribute_is_rejected_even_without_symlink_mode(self):
        info = Mock(st_mode=0o100600, st_file_attributes=__import__('stat').FILE_ATTRIBUTE_REPARSE_POINT)
        path = Mock()
        path.lstat.return_value = info
        self.assertTrue(recovery._is_link(path))


if __name__ == '__main__':
    unittest.main()
