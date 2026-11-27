"""Explicit desktop OAuth and in-memory Blogger connection. No token persistence."""
from contextlib import contextmanager
from copy import deepcopy
import logging
import re
from threading import Lock, get_ident
import uuid

from blogger_blogs import (BlogSelection, GoogleBlogsTransport, parse_blogs,
                           BloggerBlogsAuthenticationError, BloggerBlogsNetworkError)
from blogger_transport import BLOGGER_SCOPE, TIMEOUT_SECONDS

AUTH_URI = 'https://accounts.google.com/o/oauth2/auth'
TOKEN_URI = 'https://oauth2.googleapis.com/token'
CALLBACK_TIMEOUT_SECONDS = 120


class BloggerOAuthError(ValueError):
    pass


class BloggerOAuthCancelled(BloggerOAuthError):
    pass


class BloggerOAuthStateError(BloggerOAuthError):
    pass


class BloggerOAuthRefreshError(BloggerOAuthError):
    pass


def _libraries():
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow, WSGITimeoutError
        from google.auth.transport.requests import Request
        from oauthlib.oauth2 import AccessDeniedError, MismatchingStateError
        return InstalledAppFlow, WSGITimeoutError, Request, AccessDeniedError, MismatchingStateError
    except ImportError:
        raise BloggerOAuthError('Blogger 인증용 선택 의존성을 설치해야 합니다. requirements-blogger.txt를 확인하세요.') from None


@contextmanager
def _private_logs():
    # Official libraries can log authorization codes/tokens at INFO/DEBUG.
    # Suppress their records in this calling thread only, restoring filters after use.
    class Private(logging.Filter):
        def filter(self, record):
            return record.thread != thread
    thread = get_ident()
    guard = Private()
    prefixes = ('google_auth_oauthlib', 'requests_oauthlib', 'oauthlib', 'google.auth',
                'google.oauth2', 'urllib3')
    names = set(prefixes) | {name for name in list(logging.Logger.manager.loggerDict)
                             if name.startswith(prefixes)}
    loggers = [logging.getLogger(name) for name in names]
    for logger in loggers:
        logger.addFilter(guard)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeFilter(guard)


def _client_config(value):
    if type(value) is not dict or set(value) != {'installed'} or type(value['installed']) is not dict:
        raise BloggerOAuthError('Google Desktop app 형식의 OAuth 설정이 필요합니다.')
    row = value['installed']
    client_id, secret = row.get('client_id'), row.get('client_secret')
    if (type(client_id) is not str
            or re.fullmatch(r'[A-Za-z0-9_-]{1,256}\.apps\.googleusercontent\.com', client_id) is None
            or type(secret) is not str or not secret or len(secret) > 1024
            or any(ord(c) < 33 or ord(c) > 126 for c in secret)
            or row.get('auth_uri') != AUTH_URI or row.get('token_uri') != TOKEN_URI):
        raise BloggerOAuthError('OAuth 클라이언트 또는 Google 인증 서버 설정이 올바르지 않습니다.')
    # Ignore unused project metadata; never trust configurable token destinations.
    return {'installed': dict(client_id=client_id, client_secret=secret,
                              auth_uri=AUTH_URI, token_uri=TOKEN_URI)}


def prepare_client_config(value):
    """Public pure projection for explicit local-file loading; never authenticate."""
    return _client_config(value)


def _new_flow(config):
    InstalledAppFlow, *_ = _libraries()
    class TimedFlow(InstalledAppFlow):
        def fetch_token(self, **kwargs):
            kwargs['timeout'] = TIMEOUT_SECONDS
            return super().fetch_token(**kwargs)
    flow = TimedFlow.from_client_config(config, scopes=[BLOGGER_SCOPE],
                                       autogenerate_code_verifier=True)
    original_request = flow.oauth2session.request
    used = False
    def token_request(method, url, **kwargs):
        nonlocal used
        if used or method.upper() != 'POST' or url != TOKEN_URI:
            raise BloggerOAuthError('예상하지 못한 OAuth 토큰 요청을 차단했습니다.')
        used = True
        # fetch_token(**kwargs) treats unknown arguments as token form fields.
        # Apply transport controls here, not in its form-building arguments.
        kwargs.update(allow_redirects=False, timeout=TIMEOUT_SECONDS, verify=True)
        return original_request(method, url, **kwargs)
    flow.oauth2session.request = token_request
    return flow


class _RefreshRequest:
    def __init__(self):
        _, _, Request, *_ = _libraries()
        import requests
        self._session = requests.Session()
        self._request = Request(session=self._session)
        self._used = False

    def __call__(self, url, method='GET', **kwargs):
        if self._used or url != TOKEN_URI or method != 'POST':
            raise BloggerOAuthRefreshError('토큰 갱신의 추가 요청을 차단했습니다. 다시 연결하세요.')
        self._used = True
        kwargs.update(timeout=TIMEOUT_SECONDS, allow_redirects=False)
        return self._request(url=url, method=method, **kwargs)

    def close(self):
        self._session.close()


def _token(credentials):
    value = credentials.token
    scopes = credentials.granted_scopes
    if scopes is None:
        scopes = credentials.scopes
    if type(scopes) is str:
        scopes = scopes.split()
    if (type(scopes) not in (list, tuple, set, frozenset)
            or any(type(scope) is not str for scope in scopes)
            or BLOGGER_SCOPE not in scopes or type(value) is not str or len(value) > 8192
            or re.fullmatch(r'[A-Za-z0-9._~+/\-]+=*', value) is None):
        raise BloggerOAuthError('유효한 Blogger 권한과 OAuth 토큰을 확인하지 못했습니다.')
    return value


class BloggerConnection:
    """Keep privately in one session; no credentials in repr, JSON or returned catalog.

    Factories/transports are trusted test seams, not an untrusted plugin boundary.
    This class does not send drafts and never automatically replays a POST.
    """
    def __init__(self, *, flow_factory=None, refresh_request_factory=None, blogs_transport=None):
        self._flow_factory = flow_factory or _new_flow
        self._refresh_request_factory = refresh_request_factory or _RefreshRequest
        self._transport = blogs_transport or GoogleBlogsTransport()
        self._credentials = None
        self._blogs = ()
        self._catalog_id = None
        self._lock = Lock()

    def __getstate__(self):
        raise TypeError('OAuth 연결 객체를 직렬화하거나 저장할 수 없습니다.')

    @property
    def connected(self):
        return self._credentials is not None

    def connect(self, client_config, *, allow_network=False):
        if allow_network is not True:
            raise BloggerOAuthError('명시적인 Google 계정 연결 허용이 필요합니다.')
        config = _client_config(client_config)
        # Imports only; never opens browser/server/network during module import.
        _, WSGITimeoutError, _, AccessDeniedError, MismatchingStateError = _libraries()
        with self._lock:
            if self.connected:
                raise BloggerOAuthError('기존 연결을 해제한 뒤 다른 계정을 연결하세요.')
            flow = None
            try:
                with _private_logs():
                    flow = self._flow_factory(deepcopy(config))
                    credentials = flow.run_local_server(
                        host='127.0.0.1', bind_addr='127.0.0.1', port=0,
                        open_browser=True, timeout_seconds=CALLBACK_TIMEOUT_SECONDS,
                        authorization_prompt_message=None,
                        success_message='응답을 받았습니다. 앱에서 연결 결과를 확인하세요.',
                        access_type='offline', prompt='consent')
                    if not credentials.valid:
                        raise BloggerOAuthError('Google 인증 결과가 유효하지 않습니다.')
                    _token(credentials)
            except AccessDeniedError:
                raise BloggerOAuthCancelled('사용자가 Google 계정 연결을 취소했습니다.') from None
            except MismatchingStateError:
                raise BloggerOAuthStateError('OAuth 요청 상태가 일치하지 않아 연결을 차단했습니다.') from None
            except WSGITimeoutError:
                raise BloggerOAuthCancelled('Google 계정 연결 대기 시간이 초과됐습니다.') from None
            except Exception:
                raise BloggerOAuthError('Google 계정 연결에 실패했습니다. 설정과 권한을 확인하세요.') from None
            finally:
                if flow is not None:
                    # Closing HTTP resources is local only; do not mask the auth result.
                    try:
                        with _private_logs():
                            flow.oauth2session.close()
                    except Exception:
                        pass
            self._credentials = credentials
            self._blogs, self._catalog_id = (), None

    def disconnect(self):
        """Local logout, no Google revoke request. Does not reset draft attempt guards."""
        with self._lock:
            self._credentials = None
            self._blogs, self._catalog_id = (), None

    def _access_token(self):
        credentials = self._credentials
        if credentials is None:
            raise BloggerOAuthError('먼저 Google 계정을 연결하세요.')
        try:
            if not credentials.valid:
                if not credentials.refresh_token:
                    raise BloggerOAuthRefreshError()
                request = self._refresh_request_factory()
                try:
                    with _private_logs():
                        credentials.refresh(request)
                finally:
                    request.close()
                if not credentials.valid:
                    raise BloggerOAuthRefreshError()
            return _token(credentials)
        except Exception:
            self._credentials = None
            self._blogs, self._catalog_id = (), None
            raise BloggerOAuthRefreshError('인증 만료 또는 갱신 실패로 연결을 해제했습니다. 다시 연결하세요.') from None

    def list_blogs(self, *, allow_network=False):
        if allow_network is not True:
            raise BloggerOAuthError('블로그 조회를 위한 명시적 외부 요청 허용이 필요합니다.')
        with self._lock:
            # Any refresh failure must invalidate the previous selection, not reuse it.
            self._blogs, self._catalog_id = (), None
            token = self._access_token()
            try:
                raw = self._transport.get(token)
            except Exception:
                raise BloggerBlogsNetworkError('블로그 조회 중 네트워크 오류가 발생했습니다. 자동 재시도하지 않습니다.') from None
            try:
                blogs = parse_blogs(raw)
            except BloggerBlogsAuthenticationError:
                self._credentials = None
                raise
            self._blogs, self._catalog_id = blogs, str(uuid.uuid4())
            return blogs

    def select_blog(self, blog_id, *, user_selected=False):
        with self._lock:
            if (user_selected is not True or self._catalog_id is None
                    or not any(x.blog_id == blog_id for x in self._blogs)):
                raise BloggerOAuthError('현재 조회 목록에서 사용자가 블로그를 명시적으로 선택해야 합니다.')
            return BlogSelection(self._catalog_id, blog_id)

    def _selected(self, selection):
        if (type(selection) is not BlogSelection or self._catalog_id is None
                or selection.catalog_id != self._catalog_id):
            raise BloggerOAuthError('이전 연결 또는 오래된 블로그 선택은 사용할 수 없습니다.')
        for blog in self._blogs:
            if blog.blog_id == selection.blog_id:
                return blog
        raise BloggerOAuthError('선택한 블로그가 현재 조회 목록에 없습니다.')

    def selected_blog(self, selection):
        with self._lock:
            return self._selected(selection)

    def access_token_for(self, selection, *, allow_network=False):
        """Future draft caller only: do not display/store the returned short-lived token."""
        if allow_network is not True:
            raise BloggerOAuthError('토큰 사용·갱신을 명시적으로 허용해야 합니다.')
        with self._lock:
            self._selected(selection)
            return self._access_token()
