"""Pure synthetic adapter tests: no app import, snapshot files, keys or ledger."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from document_state import new_book, for_work, evidence_status
from draft_revisions import edit_sentence
from evidence_candidates import build_candidates
from manual_sources import make_source, revision
from recovery import RecoveryStore, _work_copy
from recovery_adapter import RecoveryAdapterError, build_recovery_work
from storage import validate_work


WORK_ID = '00000000-0000-4000-8000-000000000001'
OTHER_ID = '00000000-0000-4000-8000-000000000002'
CREATED_AT = '2026-11-12T10:00:00.123456+09:00'


def inputs():
    book = new_book([], WORK_ID, search_run_id='synthetic-search-run')
    flags = evidence_status(book)
    return dict(topic='가상 주제', references='가상 참고자료', draft_title='가상 제목',
                draft='가상 원고입니다.', recovery_work_id=WORK_ID, created_at=CREATED_AT,
                metadata=dict(schema_version='0.2.2', mock=True, manual_sources=[],
                              manual_sources_revision='', manual_checked_revision='',
                              document_states=book, evidence_revision=flags['evidence_revision'],
                              evidence_review_required=True, evidence_verification_status='insufficient',
                              publication_ready=False, draft_revision_history=[],
                              verification=[], checked=None, approval=False,
                              draft_version='synthetic-version', approved_version=''))


class RecoveryAdapterTests(unittest.TestCase):
    def setUp(self):
        self.args = inputs()

    def test_normal_work_matches_manual_format_and_recovery_contract(self):
        work = build_recovery_work(**self.args)
        self.assertEqual(set(work), {'블로그 주제', '참고자료', '저장한 날짜와 시간', '원고', 'work_id', 'v0.2'})
        self.assertEqual(work['블로그 주제'], self.args['topic'])
        self.assertEqual(work['참고자료'], self.args['references'])
        self.assertEqual(work['원고'], work['v0.2']['draft_body'])
        self.assertEqual(work['v0.2']['draft_title'], self.args['draft_title'])
        self.assertEqual(validate_work(work), work)
        self.assertEqual(_work_copy(work), work)
        self.assertEqual(json.loads(json.dumps(work, ensure_ascii=False)), work)

    def test_determinism_fixed_time_and_metadata_order(self):
        first = build_recovery_work(**self.args)
        other = deepcopy(self.args)
        other['metadata'] = dict(reversed(list(other['metadata'].items())))
        other['metadata']['document_states'] = dict(reversed(list(other['metadata']['document_states'].items())))
        second = build_recovery_work(**other)
        self.assertEqual(json.dumps(first, ensure_ascii=False), json.dumps(second, ensure_ascii=False))
        self.assertEqual(first['저장한 날짜와 시간'], CREATED_AT)
        self.assertEqual(build_recovery_work(**self.args), first)

    def test_invalid_uuid_and_legacy_ids_are_rejected(self):
        for value in ('legacy:synthetic.json', '../escape', WORK_ID.replace('-', ''), '',
                      '00000000-0000-4000-8000-00000000ABCD', None, True):
            with self.subTest(value=value), self.assertRaises(RecoveryAdapterError):
                build_recovery_work(**dict(self.args, recovery_work_id=value))

    def test_separate_recovery_uuid_for_explicitly_prepared_legacy_metadata(self):
        args = deepcopy(self.args)
        args['metadata']['document_states']['work_id'] = 'legacy:synthetic.json'
        before = deepcopy(args)
        with self.assertRaises(RecoveryAdapterError):
            build_recovery_work(**args)
        self.assertEqual(args, before)
        args['metadata']['document_states'] = for_work(args['metadata']['document_states'], OTHER_ID)
        args['metadata']['evidence_revision'] = evidence_status(args['metadata']['document_states'])['evidence_revision']
        args['recovery_work_id'] = OTHER_ID
        work = build_recovery_work(**args)
        self.assertEqual(work['work_id'], OTHER_ID)
        self.assertEqual(work['v0.2']['document_states']['work_id'], OTHER_ID)

    def test_invalid_or_naive_created_at_is_rejected_and_not_replaced(self):
        for value in ('', 'old', '2026-11-12', '2026-11-12T10:00:00', None, 1):
            with self.subTest(value=value), self.assertRaises(RecoveryAdapterError):
                build_recovery_work(**dict(self.args, created_at=value))

    def test_wrong_text_types_and_unknown_fields_are_rejected(self):
        for key in ('topic', 'references', 'draft_title', 'draft'):
            for value in (None, [], 1, True):
                with self.subTest(key=key, value=value), self.assertRaises(RecoveryAdapterError):
                    build_recovery_work(**dict(self.args, **{key: value}))
        for value in (None, [], 'not metadata'):
            with self.assertRaises(RecoveryAdapterError):
                build_recovery_work(**dict(self.args, metadata=value))
        for key in ('api_key', 'ledger', 'editing_work', 'selected_file'):
            args = deepcopy(self.args)
            args['metadata'][key] = 'FAKE-NOT-A-SECRET'
            with self.subTest(key=key), self.assertRaises(RecoveryAdapterError):
                build_recovery_work(**args)
        with self.assertRaises(TypeError):
            build_recovery_work(**dict(self.args, session_state={}))

    def test_title_body_and_document_identity_mismatches_are_rejected(self):
        for key, value in (('draft_title', '다른 제목'), ('draft_body', '다른 원고')):
            args = deepcopy(self.args)
            args['metadata'][key] = value
            with self.subTest(key=key), self.assertRaises(RecoveryAdapterError):
                build_recovery_work(**args)
        args = deepcopy(self.args)
        args['recovery_work_id'] = OTHER_ID
        before = deepcopy(args)
        with self.assertRaises(RecoveryAdapterError):
            build_recovery_work(**args)
        self.assertEqual(args, before)

    def test_invalid_metadata_schema_types_and_publication_flags_are_rejected(self):
        for key, value in (('approval', 'yes'), ('checked', {}), ('verification', {}),
                           ('draft_revision_history', [{}]), ('schema_version', 'future'),
                           ('publication_ready', True), ('evidence_verification_status', 'verified')):
            args = deepcopy(self.args)
            args['metadata'][key] = value
            with self.subTest(key=key), self.assertRaises(RecoveryAdapterError):
                build_recovery_work(**args)

    def test_output_is_detached_and_input_is_unchanged(self):
        before = deepcopy(self.args)
        work = build_recovery_work(**self.args)
        self.assertEqual(self.args, before)
        work['v0.2']['document_states']['work_id'] = OTHER_ID
        work['v0.2']['manual_sources'].append({'synthetic': True})
        self.assertEqual(self.args, before)

    def test_no_storage_clock_or_uuid_generation(self):
        with patch.object(RecoveryStore, 'save', side_effect=AssertionError('must not save')), \
                patch.object(RecoveryStore, 'load', side_effect=AssertionError('must not load')), \
                patch('storage.atomic_write', side_effect=AssertionError('must not write')), \
                patch('uuid.uuid4', side_effect=AssertionError('must not generate ID')):
            work = build_recovery_work(**self.args)
        self.assertEqual(work['work_id'], WORK_ID)
        self.assertEqual(work['저장한 날짜와 시간'], CREATED_AT)

    def test_approval_and_verification_are_historical_only_not_generated(self):
        args = deepcopy(self.args)
        args['metadata']['verification'] = [dict(claim=args['draft'], error_type='uncovered',
                                                status='insufficient', reason='가상 검토 결과', source_ids=[])]
        args['metadata']['checked'] = [args['topic'], args['references'], args['draft'], args['draft_title'], []]
        args['metadata']['approval'] = True
        args['metadata']['approved_version'] = args['metadata']['draft_version']
        work = build_recovery_work(**args)
        for key in ('approval', 'approved_version', 'draft_version', 'verification', 'checked'):
            self.assertEqual(work['v0.2'][key], args['metadata'][key])
        self.assertFalse(work['v0.2']['publication_ready'])
        meta = {'schema_version': '0.2.2'}
        work = build_recovery_work(**dict(self.args, metadata=meta))
        for key in ('approval', 'approved_version', 'draft_version', 'verification', 'checked'):
            self.assertNotIn(key, work['v0.2'])

    def test_inconsistent_approval_versions_are_not_accepted(self):
        for approved, version in (('', ''), ('old', 'new'), (None, 'new')):
            args = deepcopy(self.args)
            args['metadata'].update(approval=True, approved_version=approved, draft_version=version)
            with self.subTest(approved=approved), self.assertRaises(RecoveryAdapterError):
                build_recovery_work(**args)

    def test_manual_sources_candidates_and_revision_history_remain_compatible(self):
        args = deepcopy(self.args)
        source = make_source('가상 사업', '가상 기관', text='가상 사업 지원금은 50만원입니다.')
        args['draft'] = '가상 사업 지원금은 100만원입니다.'
        args['draft_title'] = '가상 사업'
        book = build_candidates(args['draft'], [source], args['draft_title'], method='lexical_v5')
        after, entry = edit_sentence(args['draft'], book['sentences'][0],
                                     '가상 사업 지원금은 추가 검토가 필요합니다.', book['context_revision'])
        args['draft'] = after
        args['metadata'].update(manual_sources=[source], manual_sources_revision=revision([source]),
                                draft_revision_history=[entry],
                                evidence_candidates=build_candidates(after, [source], args['draft_title'], method='lexical_v5'))
        before = deepcopy(args)
        work = build_recovery_work(**args)
        self.assertEqual(validate_work(work), work)
        self.assertEqual(_work_copy(work), work)
        self.assertEqual(work['v0.2']['draft_revision_history'], [entry])
        self.assertEqual(args, before)


if __name__ == '__main__':
    unittest.main()
