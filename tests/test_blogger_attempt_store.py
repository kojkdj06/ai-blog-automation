"""Durable reservations and real local process interruption with Fake POST."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from multiprocessing import get_context
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from blogger_attempt_store import AttemptStoreError, BloggerAttemptStore
from blogger_draft import (BloggerApprovalError, BloggerDraftClient, BloggerDuplicateError,
                           BloggerLedgerError, BloggerUncertainError, BloggerAuthenticationError)
from blogger_transport import HTTPResponse
from test_blogger_draft import FakeTransport, prepared, response, send, TOKEN


def _worker(path, ready, gate, post_log, stop_at=None):
    class InstrumentedStore(BloggerAttemptStore):
        def claim(self, *args):
            attempt = super().claim(*args)
            if stop_at == 'before_post':
                ready.set()
                gate.wait(15)
            return attempt

    class FakePost:
        def post(self, blog_id, body, token):
            Path(post_log).write_text('POST', encoding='ascii')
            if stop_at == 'after_post':
                ready.set()
                gate.wait(15)
            return response()

    if stop_at is None:
        ready.set()
        if not gate.wait(15):
            raise RuntimeError('Process start gate timed out.')
    try:
        send(BloggerDraftClient(FakePost(), attempt_store=InstrumentedStore(path)), prepared())
    except BloggerDuplicateError:
        pass


class AttemptStoreTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / 'ledger' / 'attempts.sqlite3'
        self.store = BloggerAttemptStore(self.path, timeout=0.1)
        self.store.initialize()
        self.draft = prepared()

    def status(self):
        return self.store.status(self.draft.request_sha256, self.draft.blog_id)

    def client(self, fake, store=None):
        return BloggerDraftClient(fake, attempt_store=store or BloggerAttemptStore(self.path))

    def test_independent_clients_one_post_and_restart_keeps_block(self):
        fake = FakeTransport()
        barrier = Barrier(2)

        def try_send():
            barrier.wait(timeout=5)
            try:
                send(self.client(fake), self.draft)
                return True
            except BloggerDuplicateError:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(lambda _: try_send(), range(2)), [True, False])
        self.assertEqual(self.status(), 'succeeded')
        with self.assertRaises(BloggerDuplicateError):
            send(self.client(fake), self.draft)
        self.assertEqual(len(fake.calls), 1)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(len(db.execute('SELECT * FROM attempts').fetchone()), 6)
        self.assertNotIn(TOKEN.encode(), self.path.read_bytes())
        self.assertNotIn(self.draft.body.encode(), self.path.read_bytes())
        self.assertNotIn(b'https://example.invalid/source', self.path.read_bytes())

    def test_independent_processes_post_once(self):
        ctx = get_context('spawn')
        gate = ctx.Event()
        events = [ctx.Event(), ctx.Event()]
        logs = [self.root / 'one', self.root / 'two']
        processes = [ctx.Process(target=_worker, args=(self.path, event, gate, log_path))
                     for event, log_path in zip(events, logs, strict=True)]
        try:
            for process in processes:
                process.start()
            self.assertTrue(all(event.wait(10) for event in events))
            gate.set()
            for process in processes:
                process.join(10)
                self.assertEqual(process.exitcode, 0)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(5)
        self.assertEqual(sum(path.exists() for path in logs), 1)
        self.assertEqual(self.status(), 'succeeded')

    def assert_interrupted_attempt_blocks(self, stage, expected_posts):
        ctx = get_context('spawn')
        ready, gate = ctx.Event(), ctx.Event()
        log = self.root / 'post'
        process = ctx.Process(target=_worker, args=(self.path, ready, gate, log, stage))
        process.start()
        try:
            self.assertTrue(ready.wait(10))
            self.assertEqual(self.status(), 'in_flight')
        finally:
            if process.is_alive():
                process.terminate()
            process.join(5)
        self.assertNotIn(process.exitcode, (0, None))
        self.assertEqual(log.exists(), expected_posts == 1)
        self.assertEqual(self.status(), 'in_flight')
        fake = FakeTransport()
        with self.assertRaises(BloggerDuplicateError):
            send(self.client(fake), self.draft)
        self.assertFalse(fake.calls)

    def test_termination_after_commit_before_post(self):
        self.assert_interrupted_attempt_blocks('before_post', 0)

    def test_termination_after_post_before_result_write(self):
        self.assert_interrupted_attempt_blocks('after_post', 1)

    def test_ledger_failures_block_send_without_recreating_missing_db(self):
        fake = FakeTransport()
        with closing(sqlite3.connect(self.path)) as lock:
            lock.execute('BEGIN IMMEDIATE')
            with self.assertRaises(BloggerLedgerError):
                send(self.client(fake, self.store), self.draft)
        with patch.object(self.store, 'claim', side_effect=AttemptStoreError()):
            with self.assertRaises(BloggerLedgerError):
                send(self.client(fake, self.store), self.draft)
        self.path.chmod(0o400)
        try:
            with self.assertRaises(BloggerLedgerError):
                send(self.client(fake, self.store), self.draft)
        finally:
            self.path.chmod(0o600)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('PRAGMA user_version=2')
        with self.assertRaises(BloggerLedgerError):
            send(self.client(fake), self.draft)
        self.path.write_bytes(b'not a database')
        with self.assertRaises(BloggerLedgerError):
            send(self.client(fake), self.draft)
        self.path.unlink()
        with self.assertRaises(BloggerLedgerError):
            send(self.client(fake), self.draft)
        with self.assertRaises(AttemptStoreError):
            self.store.initialize()
        self.assertFalse(self.path.exists())
        self.assertFalse(fake.calls)

    def test_failed_result_write_keeps_claim_and_uncertain_ui_state(self):
        fake = FakeTransport()
        with patch.object(self.store, 'finish', side_effect=AttemptStoreError()):
            with self.assertRaises(BloggerUncertainError):
                send(self.client(fake, self.store), self.draft)
        self.assertEqual(self.status(), 'in_flight')
        with self.assertRaises(BloggerDuplicateError):
            send(self.client(fake), self.draft)
        self.assertEqual(len(fake.calls), 1)

    def test_other_blogs_and_requests_are_separate_and_approval_required(self):
        fake = FakeTransport()
        client = self.client(fake)
        with self.assertRaises(BloggerApprovalError):
            send(client, self.draft, approval=None)
        self.assertEqual(self.status(), 'not_attempted')
        send(client, self.draft)
        send(client, prepared(body='서로 다른 초안'))
        fake.result = response(blog={'id': '999'})
        send(client, prepared(blog_id='999'))
        self.assertEqual(len(fake.calls), 3)

    def test_verified_rejection_and_transport_uncertainty_are_persisted(self):
        fake = FakeTransport(HTTPResponse(401, b''))
        with self.assertRaises(BloggerAuthenticationError):
            send(self.client(fake), self.draft)
        self.assertEqual(self.status(), 'rejected')
        changed = prepared(body='결과가 불확정인 초안')
        fake.result = TimeoutError(TOKEN)
        with self.assertRaises(BloggerUncertainError):
            send(self.client(fake), changed)
        self.assertEqual(self.store.status(changed.request_sha256, changed.blog_id), 'uncertain')
        restarted = self.client(fake)
        for draft in (self.draft, changed):
            with self.assertRaises(BloggerDuplicateError):
                send(restarted, draft)
        self.assertEqual(len(fake.calls), 2)
