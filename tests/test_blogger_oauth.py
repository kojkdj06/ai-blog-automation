"""Fake desktop OAuth/HTTP only; no browser, loopback binding or Google calls."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json
import logging
import pickle
import traceback
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from blogger_blogs import (BlogSelection, GoogleBlogsTransport, BLOGS_ENDPOINT, MAX_BLOGS,
                           parse_blogs, BloggerBlogsError, BloggerBlogsResponseError,
                           BloggerBlogsAuthenticationError, BloggerBlogsPermissionError,
                           BloggerBlogsNetworkError)
from blogger_oauth import (BloggerConnection, BloggerOAuthError, BloggerOAuthCancelled,
                           BloggerOAuthStateError, BloggerOAuthRefreshError, AUTH_URI,
                           TOKEN_URI, CALLBACK_TIMEOUT_SECONDS, _RefreshRequest)
from blogger_transport import HTTPResponse, BLOGGER_SCOPE, MAX_RESPONSE_BYTES, TIMEOUT_SECONDS

SECRET = 'FAKE-DESKTOP-CLIENT-SECRET'
TOKEN = 'FAKE-OAUTH-ACCESS-TOKEN'
REFRESH = 'FAKE-OAUTH-REFRESH-TOKEN'
CONFIG = {'installed': dict(client_id='fake-desktop.apps.googleusercontent.com', client_secret=SECRET,
                            auth_uri=AUTH_URI, token_uri=TOKEN_URI,
                            redirect_uris=['http://localhost'], project_id='fake-project')}


def catalog(rows=None):
    if rows is None:
        rows = [dict(id='12345', name='가상 블로그 <b>이름</b>', url='https://example.invalid/')]
    return HTTPResponse(200, json.dumps(dict(kind='blogger#blogList', items=rows)).encode())


class FakeCredentials:
    def __init__(self):
        self.valid = True
        self.token = TOKEN
        self.refresh_token = REFRESH
        self.scopes = [BLOGGER_SCOPE]
        self.granted_scopes = [BLOGGER_SCOPE]
        self.refresh_count = 0
        self.failure = None

    def refresh(self, request):
        self.refresh_count += 1
        if self.failure:
            raise self.failure
        self.valid, self.token = True, TOKEN+'-REFRESHED'


class FakeFlow:
    def __init__(self, credentials, failure=None):
        self.credentials, self.failure = credentials, failure
        self.oauth2session = MagicMock()
        self.options = None

    def run_local_server(self, **kwargs):
        self.options = kwargs
        if self.failure:
            raise self.failure
        return self.credentials


class FakeBlogs:
    def __init__(self):
        self.result = catalog()
        self.calls = []

    def get(self, token):
        self.calls.append(token)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class OAuthTests(unittest.TestCase):
    def setUp(self):
        self.credentials = FakeCredentials()
        self.flow = FakeFlow(self.credentials)
        self.factory = MagicMock(return_value=self.flow)
        self.refresh_request = MagicMock()
        self.blogs = FakeBlogs()
        self.connection = BloggerConnection(flow_factory=self.factory,
                                            refresh_request_factory=lambda: self.refresh_request,
                                            blogs_transport=self.blogs)

    def connect(self):
        self.connection.connect(CONFIG, allow_network=True)

    def selected(self):
        self.connection.list_blogs(allow_network=True)
        return self.connection.select_blog('12345', user_selected=True)

    def test_default_deny_connect_list_and_token_without_any_calls(self):
        with self.assertRaises(BloggerOAuthError):
            self.connection.connect(CONFIG)
        with self.assertRaises(BloggerOAuthError):
            self.connection.list_blogs()
        with self.assertRaises(BloggerOAuthError):
            self.connection.access_token_for(BlogSelection('old', '12345'))
        self.factory.assert_not_called()
        self.assertEqual(self.blogs.calls, [])

    def test_fixed_google_desktop_config_and_loopback_contract(self):
        before = deepcopy(CONFIG)
        self.connect()
        self.assertTrue(self.connection.connected)
        self.assertEqual(CONFIG, before)
        projected = self.factory.call_args.args[0]
        self.assertEqual(set(projected['installed']), {'client_id','client_secret','auth_uri','token_uri'})
        self.assertEqual(self.flow.options, dict(host='127.0.0.1', bind_addr='127.0.0.1', port=0,
            open_browser=True, timeout_seconds=CALLBACK_TIMEOUT_SECONDS,
            authorization_prompt_message=None,
            success_message='응답을 받았습니다. 앱에서 연결 결과를 확인하세요.',
            access_type='offline', prompt='consent'))
        self.flow.oauth2session.close.assert_called_once()
        with self.assertRaises(BloggerOAuthError):
            self.connect()

    def test_bad_or_non_google_configuration_never_starts_oauth(self):
        rows = [None, {}, {'web': CONFIG['installed']}]
        for field, value in [('token_uri','https://example.invalid/token'), ('auth_uri','http://bad'),
                             ('client_id','wrong'), ('client_secret','bad\nheader')]:
            config = deepcopy(CONFIG)
            config['installed'][field] = value
            rows.append(config)
        for row in rows:
            with self.assertRaises(BloggerOAuthError):
                self.connection.connect(row, allow_network=True)
        self.factory.assert_not_called()

    def test_cancel_state_timeout_and_other_failure_are_safe_and_disconnected(self):
        from oauthlib.oauth2 import AccessDeniedError, MismatchingStateError
        from google_auth_oauthlib.flow import WSGITimeoutError
        for failure, expected in [(AccessDeniedError(description=SECRET), BloggerOAuthCancelled),
                                  (MismatchingStateError(description=SECRET), BloggerOAuthStateError),
                                  (WSGITimeoutError(SECRET), BloggerOAuthCancelled),
                                  (RuntimeError(TOKEN), BloggerOAuthError)]:
            self.flow.failure = failure
            with self.assertRaises(expected) as safe:
                self.connect()
            self.assertNotIn(SECRET, str(safe.exception))
            self.assertNotIn(TOKEN, str(safe.exception))
            self.assertFalse(self.connection.connected)
        self.assertEqual(self.blogs.calls, [])

    def test_scope_denial_invalid_token_and_expired_connect_fail_closed(self):
        for field, value in [('granted_scopes', []),
                             ('granted_scopes', [BLOGGER_SCOPE+'.readonly']),
                             ('granted_scopes', BLOGGER_SCOPE+'.readonly'),
                             ('token', TOKEN+'\nsecret'), ('valid', False)]:
            with self.subTest(field=field):
                self.credentials = FakeCredentials()
                setattr(self.credentials, field, value)
                self.flow.credentials = self.credentials
                with self.assertRaises(BloggerOAuthError):
                    self.connect()
                self.assertFalse(self.connection.connected)

    def test_expired_token_refreshes_once_before_get_without_exposing_credentials(self):
        self.connect()
        self.credentials.valid = False
        blogs = self.connection.list_blogs(allow_network=True)
        self.assertEqual(self.credentials.refresh_count, 1)
        self.refresh_request.close.assert_called_once()
        self.assertEqual(self.blogs.calls, [TOKEN+'-REFRESHED'])
        self.assertEqual(blogs[0].blog_id, '12345')
        self.assertNotIn(TOKEN, repr(blogs))

    def test_refresh_failure_disconnects_and_invalidates_selection_no_get(self):
        self.connect()
        selection = self.selected()
        before = len(self.blogs.calls)
        self.credentials.valid = False
        self.credentials.failure = RuntimeError(REFRESH)
        with self.assertRaises(BloggerOAuthRefreshError) as failure:
            self.connection.list_blogs(allow_network=True)
        self.assertNotIn(REFRESH, str(failure.exception))
        self.assertEqual(len(self.blogs.calls), before)
        self.assertFalse(self.connection.connected)
        with self.assertRaises(BloggerOAuthError):
            self.connection.selected_blog(selection)

    def test_missing_refresh_token_fails_without_refresh_or_get(self):
        self.connect()
        self.credentials.valid, self.credentials.refresh_token = False, None
        with self.assertRaises(BloggerOAuthRefreshError):
            self.connection.list_blogs(allow_network=True)
        self.assertEqual(self.credentials.refresh_count, 0)
        self.assertEqual(self.blogs.calls, [])

    def test_explicit_selection_only_current_catalog_and_a_b_a_isolation(self):
        self.connect()
        first = self.selected()
        self.assertEqual(self.connection.selected_blog(first).blog_id, '12345')
        for kwargs in ({}, {'user_selected': True}):
            with self.assertRaises(BloggerOAuthError):
                self.connection.select_blog('99999', **kwargs)
        with self.assertRaises(BloggerOAuthError):
            self.connection.select_blog('12345')
        self.connection.list_blogs(allow_network=True)
        with self.assertRaises(BloggerOAuthError):
            self.connection.selected_blog(first)
        second = self.connection.select_blog('12345', user_selected=True)
        self.connection.disconnect()
        self.assertFalse(self.connection.connected)
        self.connect()
        third = self.selected()
        self.assertNotEqual(second.catalog_id, third.catalog_id)
        for old in (first, second):
            with self.assertRaises(BloggerOAuthError):
                self.connection.access_token_for(old, allow_network=True)

    def test_list_failure_discards_previous_catalog_without_retry(self):
        self.connect()
        for failure, expected in [(TimeoutError(TOKEN), BloggerBlogsNetworkError),
                                  (HTTPResponse(403, TOKEN.encode()), BloggerBlogsPermissionError),
                                  (HTTPResponse(500, TOKEN.encode()), BloggerBlogsNetworkError),
                                  (HTTPResponse(200,b'bad'), BloggerBlogsResponseError)]:
            self.blogs.result = catalog()
            selection = self.selected()
            before = len(self.blogs.calls)
            self.blogs.result = failure
            with self.assertRaises(expected) as safe:
                self.connection.list_blogs(allow_network=True)
            self.assertNotIn(TOKEN, str(safe.exception))
            self.assertEqual(len(self.blogs.calls), before+1)
            with self.assertRaises(BloggerOAuthError):
                self.connection.selected_blog(selection)

    def test_list_401_disconnects_no_automatic_token_refresh_or_get_retry(self):
        self.connect()
        self.blogs.result = HTTPResponse(401, TOKEN.encode())
        with self.assertRaises(BloggerBlogsAuthenticationError):
            self.connection.list_blogs(allow_network=True)
        self.assertFalse(self.connection.connected)
        self.assertEqual(self.credentials.refresh_count, 0)
        self.assertEqual(len(self.blogs.calls), 1)

    def test_connection_not_serializable_and_safe_repr_and_exception_traceback(self):
        self.connect()
        for operation in (lambda:pickle.dumps(self.connection), lambda:json.dumps(self.connection)):
            with self.assertRaises(TypeError):
                operation()
        self.assertNotIn(TOKEN, repr(self.connection))
        self.blogs.result = RuntimeError(SECRET+' '+TOKEN)
        try:
            self.connection.list_blogs(allow_network=True)
        except BloggerBlogsError as error:
            text = ''.join(traceback.format_exception(error))
            self.assertNotIn(SECRET, text)
            self.assertNotIn(TOKEN, text)

    def test_auth_recovery_does_not_reset_old_draft_attempt_or_approval_policy(self):
        from blogger_draft import (BloggerDraftClient, BloggerAuthenticationError,
                                   BloggerDuplicateError, BloggerApprovalError)
        from test_blogger_draft import FakeTransport, install_test_attempt_stores, prepared, send
        install_test_attempt_stores(self)
        fake = FakeTransport(HTTPResponse(401, b''))
        client, draft = BloggerDraftClient(fake), prepared()
        with self.assertRaises(BloggerAuthenticationError):
            send(client, draft)
        self.connect()
        self.credentials.valid = False
        selection = self.selected()
        token = self.connection.access_token_for(selection, allow_network=True)
        with self.assertRaises(BloggerDuplicateError):
            send(client, draft, access_token=token)
        with self.assertRaises(BloggerApprovalError):
            client.create_draft(draft, access_token=token, allow_network=True)
        self.assertEqual(len(fake.calls), 1)


class OfficialFlowTests(unittest.TestCase):
    def flow_server(self, state_matches):
        """Execute real Google's flow with fake browser/server and fake token HTTP."""
        browser = MagicMock()
        server = MagicMock()
        server.server_port = 45678
        callback = {}
        def make_server(host, port, app, **kwargs):
            self.assertEqual((host,port), ('127.0.0.1',0))
            def handle():
                url = browser.open.call_args.args[0]
                query = parse_qs(urlsplit(url).query)
                self.assertEqual(query['scope'], [BLOGGER_SCOPE])
                self.assertEqual(query['code_challenge_method'], ['S256'])
                self.assertTrue(query['code_challenge'][0])
                callback['state'] = query['state'][0]
                state = callback['state'] if state_matches else 'WRONG-FAKE-STATE'
                app.last_request_uri = f'http://127.0.0.1:45678/?code=FAKE-CODE&state={state}'
                # Simulate the official WSGI handler's INFO access log too.
                logging.getLogger('google_auth_oauthlib.flow').info('GET %s',app.last_request_uri)
            server.handle_request.side_effect = handle
            return server
        return browser, server, make_server

    def test_real_library_state_mismatch_blocks_token_http_and_closes_listener(self):
        browser, server, make_server = self.flow_server(False)
        with patch('google_auth_oauthlib.flow.webbrowser.get',return_value=browser), \
             patch('google_auth_oauthlib.flow.wsgiref.simple_server.make_server',side_effect=make_server), \
             patch('requests.sessions.Session.request') as http:
            with self.assertRaises(BloggerOAuthStateError):
                BloggerConnection().connect(CONFIG,allow_network=True)
        http.assert_not_called()
        server.server_close.assert_called_once()

    def test_real_flow_success_with_fake_http_pkce_no_secrets_in_debug_logs(self):
        import requests
        browser, server, make_server = self.flow_server(True)
        token_reply = requests.Response()
        token_reply.status_code = 200
        token_reply._content = json.dumps(dict(access_token=TOKEN, refresh_token=REFRESH,
            token_type='Bearer', expires_in=3600, scope=BLOGGER_SCOPE)).encode()
        token_reply.request = requests.Request('POST',TOKEN_URI,data=SECRET).prepare()
        output, errors = io.StringIO(), io.StringIO()
        connection = BloggerConnection()
        with patch('google_auth_oauthlib.flow.webbrowser.get',return_value=browser), \
             patch('google_auth_oauthlib.flow.wsgiref.simple_server.make_server',side_effect=make_server), \
             patch('requests.sessions.Session.request',return_value=token_reply) as http, \
             self.assertLogs(level='DEBUG') as logs, redirect_stdout(output), redirect_stderr(errors):
            # Non-sensitive marker ensures assertLogs itself does not fail on intentional silence.
            logging.getLogger('test.blogger.safe').debug('safe-marker')
            connection.connect(CONFIG,allow_network=True)
        self.assertTrue(connection.connected)
        self.assertEqual(http.call_count,1)
        self.assertEqual(http.call_args.args[1],TOKEN_URI)
        self.assertEqual(http.call_args.kwargs['timeout'],TIMEOUT_SECONDS)
        self.assertFalse(http.call_args.kwargs['allow_redirects'])
        self.assertIn('code_verifier',http.call_args.kwargs['data'])
        self.assertNotIn('allow_redirects',http.call_args.kwargs['data'])
        self.assertTrue(http.call_args.kwargs['verify'])
        text = '\n'.join(logs.output)+output.getvalue()+errors.getvalue()
        for secret in (TOKEN,REFRESH,SECRET,'FAKE-CODE'):
            self.assertNotIn(secret,text)
        server.server_close.assert_called_once()

    def test_refresh_request_fixed_endpoint_single_attempt_and_timeout(self):
        raw = MagicMock()
        with patch('google.auth.transport.requests.Request',return_value=raw):
            request = _RefreshRequest()
            try:
                request(TOKEN_URI,method='POST',body=b'fake')
                with self.assertRaises(BloggerOAuthRefreshError):
                    request(TOKEN_URI,method='POST',body=b'fake')
                with self.assertRaises(BloggerOAuthRefreshError):
                    request('https://example.invalid',method='POST')
            finally:
                request.close()
        self.assertEqual(raw.call_count,1)
        self.assertEqual(raw.call_args.kwargs['timeout'],TIMEOUT_SECONDS)
        self.assertFalse(raw.call_args.kwargs['allow_redirects'])

    def test_real_google_credentials_invalid_grant_is_safe_and_single_request(self):
        from google.oauth2.credentials import Credentials
        credentials = Credentials(TOKEN,refresh_token=REFRESH,token_uri=TOKEN_URI,
                                  client_id=CONFIG['installed']['client_id'],client_secret=SECRET,
                                  scopes=[BLOGGER_SCOPE],expiry=datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(hours=1))
        request = MagicMock(return_value=type('Reply',(),{'status':400,'data':b'{"error":"invalid_grant"}'})())
        connection = BloggerConnection(flow_factory=lambda _:FakeFlow(FakeCredentials()),
                                        refresh_request_factory=lambda:request, blogs_transport=FakeBlogs())
        connection.connect(CONFIG,allow_network=True)
        connection._credentials = credentials  # Inject expiry into a synthetic connected account.
        with self.assertRaises(BloggerOAuthRefreshError):
            connection.list_blogs(allow_network=True)
        self.assertEqual(request.call_count,1)
        self.assertFalse(connection.connected)


class BlogCatalogTests(unittest.TestCase):
    def test_valid_and_empty_catalog(self):
        blogs = parse_blogs(catalog())
        self.assertEqual(blogs[0].blog_id,'12345')
        self.assertEqual(parse_blogs(catalog([])),())
        self.assertEqual(parse_blogs(HTTPResponse(200,b'{"kind":"blogger#blogList"}')),())

    def test_bad_ids_names_urls_duplicate_and_oversize_reject_entire_catalog(self):
        good = dict(id='12345',name='가상',url='https://example.invalid/')
        cases = []
        for key,value in [('id',None),('id','../bad'),('id',12345),('id','１２３'),
                          ('name',''),('name',[]),('name','x'*501),('url','javascript:alert(1)'),
                          ('url','https://user:secret@example.invalid'),('url','https://bad x/'),
                          ('url',None),('url','file:///tmp/a'),('url','https://[bad'),
                          ('url','https://example.invalid:bad')]:
            row = dict(good, id='54321')
            row[key] = value
            cases.append(catalog([good,row]))
        cases += [catalog([good,good]),catalog([good]*(MAX_BLOGS+1)),
                  HTTPResponse(200,b'\xff'),HTTPResponse(200,b'{"kind":"blogger#blogList","items":{},"items":[]}'),
                  HTTPResponse(200,b'x'*(MAX_RESPONSE_BYTES+1)),HTTPResponse(200,b'['*2000),
                  HTTPResponse(200,b'{"kind":"blogger#blogList","items":null}'),
                  HTTPResponse(200,b'{"kind":"blogger#blogList","nextPageToken":"unprocessed"}')]
        for response in cases:
            with self.assertRaises(BloggerBlogsResponseError):
                parse_blogs(response)

    def test_fixed_read_only_get_no_redirect_or_url_fetch_and_bounded_read(self):
        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.status,response.read.return_value = 200,catalog().body
        with patch('blogger_blogs.request.build_opener',return_value=opener) as factory:
            result = GoogleBlogsTransport().get(TOKEN)
        self.assertTrue(parse_blogs(result))
        self.assertEqual(opener.open.call_count,1)
        req = opener.open.call_args.args[0]
        self.assertEqual(req.get_method(),'GET')
        self.assertEqual(req.full_url,BLOGS_ENDPOINT)
        self.assertIsNone(req.data)
        self.assertEqual(req.get_header('Authorization'),'Bearer '+TOKEN)
        self.assertNotIn(TOKEN,req.full_url)
        self.assertEqual(opener.open.call_args.kwargs['timeout'],TIMEOUT_SECONDS)
        response.read.assert_called_once_with(MAX_RESPONSE_BYTES+1)
        self.assertIsNone(factory.call_args.args[0].redirect_request(None,None,302,'',{},'https://example.invalid'))


if __name__ == '__main__':
    unittest.main()
