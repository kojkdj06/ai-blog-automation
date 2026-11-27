"""One work approval, exact previews, and durable bounded Fake POSTs."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
import unittest
from unittest.mock import Mock, patch
import uuid

import openai_budget as budget
import openai_work as work
from manual_sources import make_source
from openai_writer import prepare_request
from openai_budget_fixture import use_budget
from test_openai_review import fixture
from openai_review import prepare_review
from test_semantic_review import DRAFT

MODEL = 'gpt-4.1-mini'
ENV = dict(OPENAI_MODEL=MODEL, OPENAI_REVIEW_MODEL=MODEL, OPENAI_API_KEY='fake-key')
JANUARY = datetime(2026, 1, 31, 23, tzinfo=timezone.utc)
FEBRUARY = datetime(2026, 2, 1, tzinfo=timezone.utc)


def response(model=MODEL, **changes):
    return json.dumps(dict(dict(model=model, service_tier='default',
                                usage=dict(input_tokens=180, output_tokens=10, total_tokens=190)), **changes)).encode()


def _process_post(path, permit, body, start, output):
    def fake_post(_body, _key):
        with Path(path).with_suffix('.posts').open('ab') as stream:
            stream.write(b'post\n')
        return response()
    start.wait()
    with patch('openai_budget.ledger_path', return_value=Path(path)):
        try:
            budget.metered_post('generation', body, 'fake-key', fake_post, permit)
        except budget.BudgetError as failure:
            output.put(str(failure))
        else:
            output.put('sent')


class OpenAIBudgetTests(unittest.TestCase):
    def setUp(self):
        self.path = use_budget(self)
        self.enterContext(patch.dict(os.environ, ENV))
        self.rows = [make_source('가상 자료', '가상 기관', text='가상 자료 내용')]
        self.body = prepare_request('가상 주제', '', self.rows, MODEL)
        self.state = dict(active_work_id='work', topic_epoch='epoch', topic='가상 주제',
                          manual_sources=self.rows)
        self.quote = budget.quote_request('generation', self.body)
        self.limits = budget.configured_limits()

    def approval(self):
        preview = work.prepare(self.state, 'generation', self.body, str(uuid.uuid4()))
        return work.consent(self.state, preview, self.body)

    def attempts(self):
        with closing(sqlite3.connect(self.path)) as conn:
            return conn.execute('SELECT grant_id,kind,held,settled FROM attempts ORDER BY started').fetchall()

    def post(self, permit, transport, body=None):
        return budget.metered_post('generation', self.body if body is None else body,
                                   'fake-key', transport, permit)

    def test_no_approval_or_unpriced_and_unmetered_wire_never_post(self):
        post = Mock()
        with self.assertRaises(budget.BudgetError):
            self.post(None, post)
        for fields in (dict(model='unknown'), dict(service_tier='auto'), dict(tools=[]),
                       dict(max_output_tokens=2001)):
            with self.subTest(fields=fields):
                payload = dict(json.loads(self.body), **fields)
                body = json.dumps(payload).encode()
                with self.assertRaises(budget.BudgetError):
                    work.prepare(self.state, 'generation', body, 'approval')
        post.assert_not_called()
        self.assertEqual(self.attempts(), [])

    def test_three_execution_events_and_rerun_send_once(self):
        preview = work.prepare(self.state, 'generation', self.body, 'approval')
        permit = work.consent(self.state, preview, self.body)
        post = Mock(return_value=response())
        for _ in range(3):
            with self.subTest():
                self.assertEqual(work.refresh(self.state), permit.approval)
                if not post.called:
                    self.post(permit, post)
                else:
                    with self.assertRaisesRegex(budget.BudgetError, '이미 시도'):
                        self.post(permit, post)
        post.assert_called_once_with(self.body, 'fake-key')
        self.assertEqual(self.attempts(), [('approval', 'generation', self.quote.maximum, self.quote.cost(180, 10))])

    def test_double_tab_post_and_stale_tab_new_approval(self):
        first = work.prepare(self.state, 'generation', self.body, 'approval')
        other_tab = {**self.state, 'topic_epoch': 'other-session'}
        stale_preview = work.prepare(other_tab, 'generation', self.body, 'second-approval')
        permit = work.consent(self.state, first, self.body)
        with self.assertRaises(budget.BudgetError):
            work.consent(other_tab, stale_preview, self.body)
        start = Barrier(2)
        post = Mock(return_value=response())

        def send():
            start.wait()
            try:
                self.post(permit, post)
            except budget.BudgetError:
                return False
            return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            one, two = pool.submit(send), pool.submit(send)
            self.assertCountEqual([one.result(), two.result()], [True, False])
        post.assert_called_once()

    def test_multiprocess_competes_for_one_slot(self):
        permit = self.approval()
        ctx = multiprocessing.get_context('spawn')
        start, queue = ctx.Event(), ctx.Queue()
        processes = [ctx.Process(target=_process_post, args=(str(self.path), permit, self.body, start, queue))
                     for _ in range(2)]
        for process in processes:
            process.start()
        try:
            start.set()
            self.assertCountEqual([queue.get(timeout=15), queue.get(timeout=15)], ['sent', budget.SPENT])
        finally:
            for process in processes:
                if process.is_alive():
                    process.join(2)
                if process.is_alive():
                    process.terminate()
                    process.join(2)
            queue.close()
            queue.join_thread()
        self.assertEqual([p.exitcode for p in processes], [0, 0])
        self.assertEqual(self.path.with_suffix('.posts').read_bytes(), b'post\n')

    def test_work_approval_covers_generation_and_review_with_separate_preview(self):
        permit = self.approval()
        post = Mock(return_value=response())
        self.post(permit, post)
        self.state[work.APPROVAL_KEY] = work.accept_generated(self.state, permit, '가상 제목', DRAFT)
        self.state.update(draft_title='가상 제목', draft=DRAFT)
        review, rows, selection = fixture()
        body = prepare_review(review, DRAFT, rows, selections=selection)['body']
        preview = work.prepare(self.state, 'review', body, 'unused')
        self.assertTrue(preview.reuse)
        self.assertEqual(preview.approval.id, permit.approval.id)
        confirmed = work.consent(self.state, preview, body)
        for attempt in range(3):
            if attempt:
                with self.assertRaises(budget.BudgetError):
                    budget.metered_post('review', body, 'fake-key', post, confirmed)
            else:
                budget.metered_post('review', body, 'fake-key', post, confirmed)
        self.assertEqual(post.call_count, 2)
        self.assertEqual([(a, k) for a, k, *_ in self.attempts()],
                         [(permit.approval.id, 'generation'), (permit.approval.id, 'review')])

    def test_request_changes_and_A_B_A_cannot_restore_approval(self):
        permit = self.approval()
        post = Mock()
        changed = prepare_request('다른 주제', '', self.rows, MODEL)
        with self.assertRaises(budget.BudgetError):
            self.post(permit, post, changed)
        for field, changed_value in (('draft', '변경'), ('references', '다른 메모'),
                                     ('ai_generation_source_ids', ['different']),
                                     ('manual_sources', []), ('topic_epoch', 'other')):
            with self.subTest(field=field):
                permit = self.approval()
                previous = dict(self.state)
                self.state[field] = changed_value
                self.assertIsNone(work.refresh(self.state))
                self.state = {key: value for key, value in previous.items() if key != work.APPROVAL_KEY}
                with self.assertRaises(budget.BudgetError):
                    work.permit(self.state, permit, self.body)
                with self.assertRaises(budget.BudgetError):
                    self.post(permit, post)
        permit = self.approval()
        with patch.dict(os.environ, {'OPENAI_REVIEW_MODEL': 'gpt-6-luna'}):
            self.assertIsNone(work.refresh(self.state))
        with self.assertRaises(budget.BudgetError):
            self.post(permit, post)
        post.assert_not_called()

    def test_timeout_and_commit_before_exit_keep_reservation_after_restart(self):
        for use_transport in (True, False):
            with self.subTest(use_transport=use_transport):
                permit = self.approval()
                post = Mock(side_effect=TimeoutError('private text'))
                if use_transport:
                    with self.assertRaises(TimeoutError):
                        self.post(permit, post)
                    post.assert_called_once()
                else:
                    budget.reserve(self.path, permit, 'generation', self.body, self.limits)
                next_session = {key: value for key, value in self.state.items() if key != work.APPROVAL_KEY}
                self.assertIsNone(work.refresh(next_session))
                post.reset_mock()
                with self.assertRaisesRegex(budget.BudgetError, '이미 시도'):
                    self.post(permit, post)
                post.assert_not_called()
                self.assertEqual(self.attempts()[-1][2:], (self.quote.maximum, None))

    def test_only_matching_attempt_can_settle_and_malformed_usage_is_held(self):
        permit = self.approval()
        attempt, quote = budget.reserve(self.path, permit, 'generation', self.body, self.limits)
        with self.assertRaises(budget.BudgetError):
            budget._settle(self.path, 'another-attempt', 1)
        with self.assertRaises(budget.BudgetError):
            budget._settle(self.path, attempt, quote.maximum + 1)
        budget._settle(self.path, attempt, quote.cost(180, 10))
        with self.assertRaises(budget.BudgetError):
            budget._settle(self.path, attempt, 0)
        for raw in (b'not-json', b'{}', response(service_tier='priority'), response(model='another'),
                    response(usage=dict(input_tokens=True, output_tokens=0, total_tokens=1))):
            self.assertIsNone(budget._response_cost(raw, quote))
        second = self.approval()
        self.post(second, Mock(return_value=b'{}'))
        self.assertEqual(self.attempts()[-1][2:], (quote.maximum, None))

    def test_call_work_and_month_limits_with_prior_uncertainty(self):
        cap = self.quote.maximum
        permit = self.approval()
        with self.assertRaisesRegex(budget.BudgetError, '한도'):
            budget.reserve(self.path, permit, 'generation', self.body, (cap - 1, cap, cap), JANUARY)
        budget.reserve(self.path, permit, 'generation', self.body, (cap, cap, cap), JANUARY)
        permit = self.approval()
        with self.assertRaisesRegex(budget.BudgetError, '한도'):
            budget.reserve(self.path, permit, 'generation', self.body, (cap, cap, 3 * cap), FEBRUARY)
        self.state['active_work_id'] = 'another'
        permit = self.approval()
        with self.assertRaisesRegex(budget.BudgetError, '한도'):
            budget.reserve(self.path, permit, 'generation', self.body, (cap, cap, cap), FEBRUARY)
        budget.reserve(self.path, permit, 'generation', self.body, (cap, cap, 2 * cap), FEBRUARY)
        self.assertEqual(len(self.attempts()), 2)

    def test_missing_corrupt_and_locked_ledgers_fail_before_post(self):
        permit = self.approval()
        post = Mock()
        with closing(sqlite3.connect(self.path, isolation_level=None)) as conn:
            conn.execute('BEGIN IMMEDIATE')
            with self.assertRaises(budget.BudgetError):
                self.post(permit, post)
        for path in (self.path.with_name('missing.db'), self.path.with_name('corrupt.db')):
            if path.name == 'corrupt.db':
                path.write_bytes(b'invalid')
            with patch('openai_budget.ledger_path', return_value=path):
                with self.assertRaises(budget.BudgetError):
                    self.post(permit, post)
        with self.assertRaises(budget.BudgetError):
            budget.initialize(self.path)
        post.assert_not_called()

    def test_durable_rows_do_not_store_request_content_or_key(self):
        permit = self.approval()
        self.post(permit, Mock(return_value=response()))
        with closing(sqlite3.connect(self.path)) as conn:
            dump = '\n'.join(conn.iterdump())
        for secret in ('가상 주제', '가상 자료 내용', 'fake-key'):
            self.assertNotIn(secret, dump)
        self.assertIn(budget.sha(self.body), dump)
