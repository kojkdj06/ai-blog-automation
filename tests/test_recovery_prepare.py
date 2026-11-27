"""Public validation policy and non-generating history validation."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from recovery import (DEFAULT_MAX_BYTES, RecoveryError, RecoveryLimitError,
                      RecoveryStore, _work_copy, prepare_recovery_work)
from recovery_adapter import build_recovery_work
from test_recovery_adapter import inputs
from draft_revisions import edit_sentence
from evidence_candidates import build_candidates


class RecoveryPrepareTests(unittest.TestCase):
    def test_public_private_policy_equivalence_and_detachment(self):
        work = build_recovery_work(**inputs())
        work['extra'] = 'omitted'
        work['v0.2']['extra'] = 'omitted'
        before = deepcopy(work)
        prepared = prepare_recovery_work(work)
        self.assertEqual(prepared, _work_copy(work))
        self.assertEqual(work, before)
        prepared['v0.2']['document_states']['work_id'] = 'changed'
        self.assertEqual(work, before)

    def test_invalid_max_bytes_matches_store_constructor(self):
        work = build_recovery_work(**inputs())
        for limit in (None, True, False, 0, -1, 1.5, '1024'):
            for call in (lambda: prepare_recovery_work(work, max_bytes=limit),
                         lambda: RecoveryStore(max_bytes=limit),
                         lambda: build_recovery_work(**inputs(), max_bytes=limit)):
                with self.subTest(limit=limit), self.assertRaises(RecoveryLimitError):
                    call()

    def test_byte_budget_policy_is_shared_with_save_before_io(self):
        work = build_recovery_work(**inputs())
        for limit in (1, 100, DEFAULT_MAX_BYTES):
            store = RecoveryStore(max_bytes=limit)
            if limit == DEFAULT_MAX_BYTES:
                self.assertEqual(prepare_recovery_work(work, max_bytes=limit), _work_copy(work, limit))
                self.assertEqual(build_recovery_work(**inputs(), max_bytes=limit), work)
            else:
                with self.assertRaises(RecoveryLimitError):
                    prepare_recovery_work(work, max_bytes=limit)
                with self.assertRaises(RecoveryLimitError):
                    build_recovery_work(**inputs(), max_bytes=limit)
                with patch.object(store, '_locked', side_effect=AssertionError('no file access')):
                    with self.assertRaises(RecoveryLimitError):
                        store.save(work, expected_sha256=None)

    def test_invalid_work_error_preserved(self):
        for work in ({}, None):
            with self.assertRaises(RecoveryError) as public:
                prepare_recovery_work(work)
            with self.assertRaises(RecoveryError) as private:
                _work_copy(work)
            self.assertIs(type(public.exception), type(private.exception))

    def test_history_deterministic_immutable_without_clock_uuid_or_io(self):
        args = inputs()
        draft = args['draft']
        book = build_candidates(draft, [], args['draft_title'], method='lexical_v5')
        after, entry = edit_sentence(draft, book['sentences'][0], '가상 수정 문장입니다.', book['context_revision'])
        args['draft'] = after
        args['metadata']['draft_revision_history'] = [entry]
        before = deepcopy(args)
        with patch('draft_revisions.uuid.uuid4', side_effect=AssertionError('no UUID generation')), \
                patch('draft_revisions.datetime') as clock, \
                patch('recovery.datetime') as recovery_clock, \
                patch('builtins.open', side_effect=AssertionError('no file I/O')), \
                patch('recovery.os.open', side_effect=AssertionError('no OS file I/O')), \
                patch('recovery.atomic_write', side_effect=AssertionError('no write')):
            from datetime import datetime
            clock.fromisoformat.side_effect = datetime.fromisoformat
            clock.now.side_effect = AssertionError('no clock')
            recovery_clock.now.side_effect = AssertionError('no clock')
            first = build_recovery_work(**args)
            second = prepare_recovery_work(first)
            self.assertEqual(first, second)
            self.assertEqual(build_recovery_work(**args), first)
            clock.now.assert_not_called()
            recovery_clock.now.assert_not_called()
        self.assertEqual(args, before)
