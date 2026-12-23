"""Synthetic Blogger draft tests only. No Google login or external requests."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import date, datetime
import io
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Event
import traceback
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError
from uuid import uuid4

from blogger_attempt_store import BloggerAttemptStore

from blogger_draft import (prepare_draft, approve_draft, BloggerDraftClient,
                           BloggerDraftError, BloggerApprovalError, BloggerDuplicateError,
                           BloggerAuthenticationError, BloggerPermissionError, BloggerRequestError,
                           BloggerUncertainError, BloggerTimeoutError, BloggerResponseError,
                           MAX_BODY_CHARS, MAX_REQUEST_BYTES, MAX_SOURCES)
from blogger_transport import (GoogleDraftTransport, HTTPResponse, MAX_RESPONSE_BYTES,
                               TIMEOUT_SECONDS, draft_endpoint, BLOGGER_SCOPE)
import publication

TOKEN = 'FAKE-TEST-TOKEN-NOT-A-CREDENTIAL'
CITED = '가상 검토 원고입니다. [자료 ID: s1]'


def cited_source(**overrides):
    return dict(dict(source_id='s1', title='가상 인용 출처', publisher='가상 기관', url='https://example.invalid/source'),
                **overrides)


def prepared(**overrides):
    values = dict(blog_id='12345', title='가상 제목', body=CITED + '\n둘째 줄입니다.',
                  sources=[cited_source()], base_date=date(2026, 12, 1))
    values.update(overrides)
    return prepare_draft(**values)


def approved(draft):
    return approve_draft(draft, human_confirmed=True, reviewed_revision=draft.revision,
                         approve_transfer=True)


def response(**overrides):
    value = dict(kind='blogger#post', id='67890', blog={'id': '12345'}, status='DRAFT')
    value.update(overrides)
    return HTTPResponse(200, json.dumps(value, ensure_ascii=False).encode('utf-8'))


class FakeTransport:
    def __init__(self, result=None):
        self.result = response() if result is None else result
        self.calls = []

    def post(self, blog_id, body, token):
        self.calls.append((blog_id, body, token))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def send(client, draft, **kwargs):
    values = dict(approval=approved(draft), allow_network=True, access_token=TOKEN)
    values.update(kwargs)
    return client.create_draft(draft, **values)


def install_test_attempt_stores(test):
    """Default clients in existing Fake tests use private, isolated SQLite files."""
    temporary = TemporaryDirectory()
    test.addCleanup(temporary.cleanup)

    def new_store():
        store = BloggerAttemptStore(Path(temporary.name) / str(uuid4()) / 'attempts.sqlite3')
        store.initialize()
        return store

    factory = patch('blogger_draft.BloggerAttemptStore', side_effect=new_store)
    factory.start()
    test.addCleanup(factory.stop)


class DraftContractTests(unittest.TestCase):
    def setUp(self):
        install_test_attempt_stores(self)

    def test_projection_determinism_hashes_and_input_immutability(self):
        rows = [cited_source(), cited_source(source_id='s2', title='인용하지 않은 자료')]
        original = deepcopy(rows)
        draft = prepared(sources=rows)
        self.assertEqual(draft, prepared(sources=rows))
        self.assertEqual(len(draft.revision), 64)
        self.assertEqual(len(draft.request_sha256), 64)
        self.assertEqual(rows, original)
        rows[0]['title'] = '나중 변경'
        self.assertEqual(draft.sources, (original[0],))  # only what the draft cites is kept and sent
        self.assertNotIn('인용하지 않은 자료', draft.request_bytes.decode())
        self.assertEqual(set(json.loads(draft.request_bytes)), {'title', 'content'})

    def test_the_request_is_the_publication_copy_the_person_sees(self):
        draft = prepared(body='도입입니다.\n\n## 첫째 사례\n\n사실 하나입니다. [자료 ID: s1] 사실 둘입니다. [자료 ID: s2]',
                         sources=[cited_source(), cited_source(source_id='s2', title='둘째 출처', url='')])
        copy = publication.build('가상 제목', draft.body, draft.sources, date(2026, 12, 1))
        self.assertEqual(draft.copy, copy)
        content = json.loads(draft.request_bytes)['content']
        self.assertEqual(content, copy.html)
        self.assertNotIn('자료 ID', content)
        self.assertIn('<h2>첫째 사례</h2><p>사실 하나입니다. 사실 둘입니다. [1][2]</p>', content)
        self.assertIn('<p>작성 기준일: 2026년 12월 1일<br>', content)
        self.assertIn('<li>[1] <a href="https://example.invalid/source" rel="noopener noreferrer">가상 인용 출처</a>'
                      ' · 가상 기관</li><li>[2] 둘째 출처 · 가상 기관</li>', content)

    def test_same_post_on_a_later_day_is_the_same_post_with_different_bytes(self):
        first, later = prepared(), prepared(base_date=date(2026, 12, 2))
        self.assertEqual(first.revision, later.revision)
        self.assertNotEqual(first.request_sha256, later.request_sha256)
        for sent, result, state in ((first, None, 'succeeded'), (later, TimeoutError(), 'uncertain')):
            with self.subTest(state=state):
                fake = FakeTransport(result)
                client = BloggerDraftClient(fake)
                with self.assertRaises(BloggerApprovalError):  # yesterday's approval does not cover today's bytes
                    send(client, later, approval=approved(first))
                try:
                    send(client, sent)
                except BloggerUncertainError:
                    pass
                for draft in (first, later):
                    self.assertEqual(client.attempt_state(draft), state)
                    with self.assertRaises(BloggerDuplicateError):
                        send(client, draft)
                self.assertEqual(len(fake.calls), 1)

    def test_plain_text_html_and_source_links_cannot_execute_markup(self):
        with self.assertRaises(BloggerDraftError):
            prepared(title='<img src=x onerror=alert(1)>', body='<script>alert(1)</script>\r\n& 원고 [자료 ID: s1]',
                     sources=[cited_source(title='<img src=x>', url='https://example.invalid/?q=" onmouseover="x')])

    def test_html_conversion_and_no_resource_fetch(self):
        draft = prepared(title='<b>\'제목\' & "제목"</b>',
                         body='## <b>소제목</b>\r\n<script>x</script>\r\n& 본문입니다. [자료 ID: s1]\r\n'
                              '금액은 <i>1만 원에서 2만 원으로, 인원은 3명에서 4명으로 바뀝니다.',
                         sources=[cited_source(title='<img src=x>', publisher='<u>기관', url='https://example.invalid/?q="x"&a=1')])
        wire = json.loads(draft.request_bytes)
        self.assertEqual(wire['title'], '&lt;b&gt;\'제목\' &amp; "제목"&lt;/b&gt;')
        self.assertIn('<h2>&lt;b&gt;소제목&lt;/b&gt;</h2><p>&lt;script&gt;x&lt;/script&gt;</p><p>&amp; 본문입니다. [1]</p>',
                      wire['content'])
        self.assertIn('q=&quot;x&quot;&amp;a=1', wire['content'])
        # Every tag in the request is one the app itself writes, with the app's own attributes.
        tags = set(re.findall(r'<[^>]*>', wire['content']))
        self.assertIn('<td style="border:1px solid #cccccc;padding:6px;">', tags)
        self.assertLessEqual({re.match(r'</?([a-z0-9]+)', tag).group(1) for tag in tags},
                             {'p', 'br', 'h2', 'ul', 'li', 'a', 'table', 'tr', 'th', 'td'})
        self.assertNotIn('javascript:', wire['content'])

    def test_blank_bad_types_and_path_injection_rejected(self):
        cases = [dict(title=' '), dict(title=None), dict(body=''), dict(body=[]),
                 dict(blog_id=''), dict(blog_id=123), dict(blog_id='../posts/publish'),
                 dict(blog_id='123?isDraft=false'), dict(blog_id='１２３'),
                 dict(title='x\x00'), dict(body='x\ud800'), dict(sources={}), dict(sources=['s1']),
                 dict(sources=[cited_source(token=TOKEN)]), dict(sources=[cited_source(text='원문')]),
                 dict(sources=[cited_source(title=None)]), dict(sources=[cited_source(title='x\x00')]),
                 dict(sources=[cited_source(publisher='x\ud800')]), dict(sources=[cited_source(), cited_source()]),
                 dict(sources=[]), dict(base_date=None), dict(base_date='2026-12-01'),
                 dict(base_date=datetime(2026, 12, 1))]
        for values in cases:
            with self.subTest(values=list(values)), self.assertRaises(BloggerDraftError):
                prepared(**values)

    def test_unsafe_source_links_rejected(self):
        for url in ('javascript:alert(1)', 'data:text/html,x', 'file:///tmp/x',
                    'https://user:password@example.invalid/', 'https://example.invalid/a\nb',
                    'https://example.invalid/a b', 'https://example.invalid:bad/',
                    'https://example.invalid\\evil/', 'https://[bad'):
            with self.subTest(url=url), self.assertRaises(BloggerDraftError):
                prepared(sources=[cited_source(url=url)])
        self.assertNotIn('<a ', prepared(sources=[cited_source(url='')]).copy.html)  # no address, no link

    def test_bounds_and_final_utf8_wire_budget(self):
        self.assertLessEqual(len(prepared(body='가' * 100_000).request_bytes), MAX_REQUEST_BYTES)
        for values in (dict(title='a' * 501), dict(body='a' * (MAX_BODY_CHARS + 1)),
                       dict(body='<' * MAX_BODY_CHARS),
                       dict(sources=[cited_source(title='가' * 501)]),
                       dict(sources=[cited_source(source_id=f's{n}') for n in range(MAX_SOURCES + 1)])):
            with self.assertRaises(BloggerDraftError):
                prepared(**values)

    def test_human_review_and_separate_transfer_approval_both_required(self):
        draft = prepared()
        for values in ({}, dict(human_confirmed=True), dict(approve_transfer=True),
                       dict(human_confirmed=True, approve_transfer=True, reviewed_revision='old'),
                       dict(human_confirmed=1, approve_transfer=True, reviewed_revision=draft.revision)):
            with self.assertRaises(BloggerApprovalError):
                approve_draft(draft, **values)
        self.assertEqual(approved(draft).reviewed_revision, draft.revision)

    def test_tampered_prepared_request_rejected_before_transport(self):
        draft = prepared()
        fake = FakeTransport()
        forged = replace(draft.copy, html='<script>x</script>')
        for altered in (replace(draft, request_bytes=b'{"status":"LIVE"}'), replace(draft, copy=forged),
                        replace(draft, revision='0'*64), replace(draft, blog_id='99'),
                        replace(draft, base_date=date(2026, 12, 2))):
            with self.assertRaises(BloggerDraftError):
                BloggerDraftClient(fake).create_draft(altered, approval=approved(draft),
                                                     allow_network=True, access_token=TOKEN)
        self.assertEqual(fake.calls, [])


class DraftClientTests(unittest.TestCase):
    def setUp(self):
        install_test_attempt_stores(self)

    def test_defaults_missing_approval_and_ai_like_flags_never_send(self):
        draft = prepared()
        fake = FakeTransport()
        client = BloggerDraftClient(fake)
        for kwargs in ({}, dict(allow_network=True, access_token=TOKEN),
                       dict(approval=approved(draft), access_token=TOKEN),
                       dict(approval={'publication_ready': True, 'verified': True},
                            allow_network=True, access_token=TOKEN),
                       dict(approval=approved(draft), allow_network=1, access_token=TOKEN)):
            with self.assertRaises(BloggerApprovalError):
                client.create_draft(draft, **kwargs)
        self.assertEqual(client.attempt_state(draft), 'not_attempted')
        self.assertEqual(fake.calls, [])

    def test_title_body_blog_or_selected_link_changes_invalidate_approval(self):
        old = prepared()
        fake = FakeTransport()
        for changed in (prepared(title='변경 제목'), prepared(body='변경 원고'), prepared(blog_id='999'),
                        prepared(sources=[cited_source(url='https://example.invalid/other')]),
                        prepared(sources=[cited_source(title='다른 제목')]), prepared(body=old.body.replace('\n', ' '))):
            self.assertNotEqual(changed.revision, old.revision)
            with self.assertRaises(BloggerApprovalError):
                send(BloggerDraftClient(fake), changed, approval=approved(old))
        self.assertEqual(fake.calls, [])

    def test_success_returns_only_minimal_verified_draft_receipt(self):
        draft = prepared()
        before = deepcopy(draft)
        fake = FakeTransport(response(author={'displayName': 'FAKE-PRIVATE'}, content='FAKE-PRIVATE'))
        client = BloggerDraftClient(fake)
        receipt = send(client, draft)
        self.assertEqual(receipt.post_id, '67890')
        self.assertEqual(receipt.blog_id, draft.blog_id)
        self.assertEqual(receipt.status, 'DRAFT')
        self.assertEqual(receipt.request_sha256, draft.request_sha256)
        self.assertEqual(set(asdict(receipt)), {'post_id', 'blog_id', 'status', 'revision', 'request_sha256'})
        self.assertNotIn('FAKE-PRIVATE', repr(receipt))
        self.assertEqual(fake.calls, [(draft.blog_id, draft.request_bytes, TOKEN)])
        self.assertEqual(draft, before)
        self.assertEqual(client.attempt_state(draft), 'succeeded')
        with self.assertRaises(BloggerDuplicateError):
            send(client, draft)
        self.assertEqual(len(fake.calls), 1)

    def test_invalid_draft_id_blog_status_and_json_are_uncertain(self):
        malformed = [response(status='LIVE'), response(status='SCHEDULED'), response(status='draft'),
                     response(status=None), response(id=''), response(id=67890),
                     response(blog={'id': 'other'}), response(blog=None), response(kind='wrong'),
                     HTTPResponse(201, b'{"kind":"blogger#post","id":"1","blog":{"id":"12345"}}'),
                     HTTPResponse(200, b'\xffPRIVATE'), HTTPResponse(200, b'[]'),
                     HTTPResponse(200, b'{"status":"DRAFT","status":"LIVE"}'),
                     HTTPResponse(200, b'[' * 2000), HTTPResponse(200, b'x'*(MAX_RESPONSE_BYTES+1)),
                     HTTPResponse(200, 'not bytes'), HTTPResponse(True, b'{}'), None]
        for raw in malformed:
            with self.subTest(kind=type(raw).__name__):
                fake = FakeTransport()
                fake.result = raw
                client = BloggerDraftClient(fake)
                draft = prepared()
                with self.assertRaises(BloggerResponseError):
                    send(client, draft)
                self.assertEqual(client.attempt_state(draft), 'uncertain')
                with self.assertRaises(BloggerDuplicateError):
                    send(client, draft)
                self.assertEqual(len(fake.calls), 1)

    def test_auth_permission_and_http_errors_have_distinct_safe_types(self):
        for status, error_type in ((401, BloggerAuthenticationError), (403, BloggerPermissionError),
                                   (400, BloggerRequestError), (429, BloggerRequestError),
                                   (408, BloggerUncertainError), (409, BloggerUncertainError),
                                   (500, BloggerUncertainError), (302, BloggerUncertainError)):
            fake = FakeTransport(HTTPResponse(status, TOKEN.encode()))
            client = BloggerDraftClient(fake)
            draft = prepared()
            with self.assertRaises(error_type) as failure:
                send(client, draft)
            self.assertNotIn(TOKEN, str(failure.exception))
            with self.assertRaises(BloggerDuplicateError):
                send(client, draft)
            self.assertEqual(len(fake.calls), 1)

    def test_timeout_wrapped_timeout_and_unexpected_errors_never_retry_or_leak(self):
        for error, error_type in ((TimeoutError(TOKEN), BloggerTimeoutError),
                                   (URLError(TimeoutError(TOKEN)), BloggerTimeoutError),
                                   (RuntimeError(TOKEN), BloggerUncertainError)):
            draft = prepared()
            fake = FakeTransport(error)
            client = BloggerDraftClient(fake)
            try:
                send(client, draft)
            except error_type as failure:
                text = ''.join(traceback.format_exception(failure))
                self.assertNotIn(TOKEN, text)
                self.assertTrue(failure.__suppress_context__)
            else:
                self.fail('Expected a safe failure')
            self.assertEqual(client.attempt_state(draft), 'uncertain')
            with self.assertRaises(BloggerDuplicateError):
                send(client, draft)
            self.assertEqual(len(fake.calls), 1)
            self.assertNotIn(TOKEN, repr(client.__dict__))

    def test_bad_token_never_sends_and_does_not_consume_attempt(self):
        draft = prepared()
        fake = FakeTransport()
        client = BloggerDraftClient(fake)
        for value in (None, '', TOKEN+'\r\nInjected: bad', '가상토큰', 'x'*8193):
            with self.assertRaises(BloggerAuthenticationError):
                send(client, draft, access_token=value)
        self.assertEqual(fake.calls, [])
        self.assertEqual(client.attempt_state(draft), 'not_attempted')

    def test_execution_control_exception_propagates_but_blocks_duplicate(self):
        class Interrupted(BaseException):
            pass
        draft = prepared()
        fake = FakeTransport(Interrupted())
        client = BloggerDraftClient(fake)
        with self.assertRaises(Interrupted):
            send(client, draft)
        self.assertEqual(client.attempt_state(draft), 'in_flight')
        with self.assertRaises(BloggerDuplicateError):
            send(client, draft)
        self.assertEqual(len(fake.calls), 1)

    def test_concurrent_same_payload_has_one_post(self):
        entered, release = Event(), Event()
        fake = FakeTransport()
        original = fake.post
        def slow(*args):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('Test synchronization failed')
            return original(*args)
        fake.post = slow
        client = BloggerDraftClient(fake)
        draft = prepared()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(send, client, draft)
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(BloggerDuplicateError):
                    send(client, draft)
            finally:
                release.set()
            self.assertEqual(first.result().status, 'DRAFT')
        self.assertEqual(len(fake.calls), 1)

    def test_attempt_memory_bound_does_not_evict_prior_guards(self):
        fake = FakeTransport()
        client = BloggerDraftClient(fake)
        with patch('blogger_draft.MAX_ATTEMPTS', 2):
            send(client, prepared(title='첫째'))
            send(client, prepared(title='둘째'))
            with self.assertRaises(BloggerDraftError):
                send(client, prepared(title='셋째'))
            with self.assertRaises(BloggerDuplicateError):
                send(client, prepared(title='첫째'))
        self.assertEqual(len(fake.calls), 2)


class DraftTransportTests(unittest.TestCase):
    def setUp(self):
        install_test_attempt_stores(self)

    def test_fixed_host_draft_only_post_bounded_read_and_no_redirect(self):
        opener = MagicMock()
        stream = opener.open.return_value.__enter__.return_value
        stream.status, stream.read.return_value = 201, response().body
        draft = prepared()
        client = BloggerDraftClient()
        with patch('blogger_transport.request.build_opener', return_value=opener) as factory:
            receipt = send(client, draft)
        self.assertEqual(receipt.status, 'DRAFT')
        self.assertEqual(opener.open.call_count, 1)
        req = opener.open.call_args.args[0]
        self.assertEqual(req.get_method(), 'POST')
        self.assertEqual(req.full_url, 'https://www.googleapis.com/blogger/v3/blogs/12345/posts?isDraft=true')
        self.assertEqual(req.data, draft.request_bytes)
        self.assertEqual(req.get_header('Authorization'), 'Bearer '+TOKEN)
        self.assertNotIn(TOKEN, req.full_url)
        self.assertNotIn(TOKEN.encode(), req.data)
        self.assertEqual(opener.open.call_args.kwargs['timeout'], TIMEOUT_SECONDS)
        stream.read.assert_called_once_with(MAX_RESPONSE_BYTES+1)
        self.assertIsNone(factory.call_args.args[0].redirect_request(None, None, 302, '', {}, 'https://example.invalid'))
        self.assertEqual(BLOGGER_SCOPE, 'https://www.googleapis.com/auth/blogger')
        self.assertFalse(any(hasattr(client, name) for name in ('publish', 'schedule', 'update', 'delete', 'retry')))

    def test_http_error_body_not_read_and_connection_closed(self):
        content = io.BytesIO(TOKEN.encode())
        failure = HTTPError(draft_endpoint('12345'), 401, TOKEN, {}, content)
        opener = MagicMock()
        opener.open.side_effect = failure
        with patch('blogger_transport.request.build_opener', return_value=opener):
            with self.assertRaises(BloggerAuthenticationError) as safe:
                send(BloggerDraftClient(), prepared())
        self.assertTrue(content.closed)
        self.assertNotIn(TOKEN, str(safe.exception))


if __name__ == '__main__':
    unittest.main()
