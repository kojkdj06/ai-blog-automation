"""Explicit, version-bound, draft-only Blogger contract; no UI or saved state.

Human confirmation is supplied by a trusted caller, never inferred from AI results.
This is not a cryptographic proof of a person's identity or factual correctness.
"""
from dataclasses import dataclass, field
import hashlib
from html import escape
import json
import re
from threading import Lock
from urllib.error import URLError
from urllib.parse import urlsplit

from blogger_attempt_store import AttemptExists, AttemptStoreError, BloggerAttemptStore
from blogger_transport import (DraftTransport, GoogleDraftTransport, HTTPResponse,
                               MAX_RESPONSE_BYTES, draft_endpoint)

MAX_REQUEST_BYTES = 512 * 1024
MAX_BODY_CHARS = 200_000
MAX_TITLE_CHARS = 500
MAX_SOURCES = 50
MAX_ATTEMPTS = 256
RENDER_VERSION = 'blogger_plain_text_v1'


class BloggerDraftError(ValueError):
    pass


class BloggerApprovalError(BloggerDraftError):
    pass


class BloggerDuplicateError(BloggerDraftError):
    pass


class BloggerLedgerError(BloggerDraftError):
    pass


class BloggerAuthenticationError(BloggerDraftError):
    pass


class BloggerPermissionError(BloggerDraftError):
    pass


class BloggerRequestError(BloggerDraftError):
    pass


class BloggerUncertainError(BloggerDraftError):
    """Creation may have succeeded: reconcile in Blogger before any new attempt."""


class BloggerTimeoutError(BloggerUncertainError):
    pass


class BloggerResponseError(BloggerUncertainError):
    pass


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def _hash(value):
    return hashlib.sha256(value).hexdigest()


def _text(value, limit):
    if (type(value) is not str or not value.strip() or len(value) > limit
            or any(ord(c) < 32 and c not in '\n\r\t' for c in value)
            or any(0xD800 <= ord(c) <= 0xDFFF for c in value)):
        raise BloggerDraftError('초안 입력의 자료형·내용·크기 또는 문자 형식이 올바르지 않습니다.')
    return value


@dataclass(frozen=True)
class SourceLink:
    title: str
    url: str


@dataclass(frozen=True)
class PreparedDraft:
    blog_id: str
    title: str = field(repr=False)
    body: str = field(repr=False)
    sources: tuple[SourceLink, ...] = field(repr=False)
    revision: str
    request_sha256: str
    request_bytes: bytes = field(repr=False)


def source_links(sources):
    """Validate explicit {title, url} rows into SourceLink values (shared with publication copies)."""
    links = []
    for row in sources:
        if type(row) is SourceLink:
            label, url = row.title, row.url
        elif type(row) is dict and set(row) == {'title', 'url'}:
            label, url = row['title'], row['url']
        else:
            raise BloggerDraftError('선택 출처는 제목과 URL만 전달해야 합니다.')
        _text(label, MAX_TITLE_CHARS)
        _text(url, 4096)
        try:
            parts = urlsplit(url)
            valid = (parts.scheme in ('https', 'http') and bool(parts.hostname)
                     and not parts.username and not parts.password
                     and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)
                     and '\\' not in url)
            parts.port
        except ValueError:
            valid = False
        if not valid:
            raise BloggerDraftError('출처 링크는 인증 정보 없는 HTTP(S) URL이어야 합니다.')
        links.append(SourceLink(label, url))
    return links


_HEADING = re.compile(r'## +(\S.*)')


def body_html(text):
    """Escape plain text into paragraphs; line breaks become <br> (user markup is never interpreted).

    A line that starts with "## " becomes an <h2> (escaped text); without such lines the output is one <p>.
    """
    # Preserve visible line boundaries; the revision still binds original CR/LF bytes.
    lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    if not any(_HEADING.fullmatch(line) for line in lines):
        return '<p>' + escape(text).replace('\r\n', '\n').replace('\r', '\n').replace('\n', '<br>') + '</p>'
    parts, block = [], []

    def flush():
        while block and not block[0].strip():
            block.pop(0)
        while block and not block[-1].strip():
            block.pop()
        if block:
            parts.append('<p>' + '<br>'.join(escape(line) for line in block) + '</p>')
        block.clear()

    for line in lines:
        heading = _HEADING.fullmatch(line)
        if heading:
            flush()
            parts.append('<h2>' + escape(heading.group(1).strip()) + '</h2>')
        else:
            block.append(line)
    flush()
    return ''.join(parts)


def link_html(link):
    return ('<a href="' + escape(link.url, quote=True) + '" rel="noopener noreferrer">'
            + escape(link.title) + '</a>')


def prepare_draft(blog_id, title, body, sources=()):
    """Project explicitly selected {title, url} links; never fetch links or edit input.

    Title/body are plain text, including AI Markdown/HTML. Only generated p/br/h2/a
    markup is used; user HTML is escaped, not interpreted. No images/resources.
    """
    try:
        endpoint = draft_endpoint(blog_id)
    except ValueError:
        raise BloggerDraftError('블로그 ID 형식이 올바르지 않습니다.') from None
    _text(title, MAX_TITLE_CHARS)
    _text(body, MAX_BODY_CHARS)
    if type(sources) not in (list, tuple) or len(sources) > MAX_SOURCES:
        raise BloggerDraftError('선택 출처 목록이 올바르지 않거나 한도를 초과했습니다.')
    links = source_links(sources)
    html = body_html(body)
    if links:
        html += '<p>출처</p><ul>' + ''.join('<li>' + link_html(link) + '</li>' for link in links) + '</ul>'
    # The resource title is escaped too: user-supplied markup must remain text.
    wire = _json({'title': escape(title), 'content': html})
    if len(wire) > MAX_REQUEST_BYTES:
        raise BloggerDraftError('초안 요청의 UTF-8 크기 제한을 초과했습니다.')
    revision = _hash(_json(dict(blog_id=blog_id, title=title, body=body,
                               sources=[dict(title=x.title, url=x.url) for x in links],
                               render_version=RENDER_VERSION)))
    return PreparedDraft(blog_id, title, body, tuple(links), revision,
                         _hash(endpoint.encode() + b'\n' + wire), wire)


def _checked(draft):
    if type(draft) is not PreparedDraft:
        raise BloggerDraftError('현재 초안 요청이 올바르지 않습니다.')
    fresh = prepare_draft(draft.blog_id, draft.title, draft.body, draft.sources)
    if draft != fresh:
        raise BloggerDraftError('현재 초안과 실제 전송 내용이 일치하지 않습니다.')
    return fresh


@dataclass(frozen=True)
class DraftApproval:
    reviewed_revision: str
    request_sha256: str


def approve_draft(draft, *, human_confirmed=False, reviewed_revision=None,
                  approve_transfer=False):
    """Separate human current-version review AND explicit draft-transfer approval.

    The caller must obtain these from the person, not publication_ready/AI output.
    This value is ephemeral; do not save it to work/recovery JSON or restore it.
    """
    current = _checked(draft)
    if (human_confirmed is not True or approve_transfer is not True
            or reviewed_revision != current.revision):
        raise BloggerApprovalError('현재 버전의 사람 확인과 별도 초안 전송 승인이 필요합니다.')
    return DraftApproval(current.revision, current.request_sha256)


@dataclass(frozen=True)
class DraftReceipt:
    post_id: str
    blog_id: str
    status: str
    revision: str
    request_sha256: str


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def _receipt(response, draft):
    try:
        if (type(response) is not HTTPResponse or type(response.body) is not bytes
                or len(response.body) > MAX_RESPONSE_BYTES):
            raise ValueError()
        data = json.loads(response.body, object_pairs_hook=_unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if (type(data) is not dict or data.get('kind') != 'blogger#post'
                or data.get('status') != 'DRAFT'
                or type(data.get('id')) is not str
                or re.fullmatch(r'[0-9]{1,32}', data['id']) is None
                or type(data.get('blog')) is not dict
                or data['blog'].get('id') != draft.blog_id):
            raise ValueError()
    except (ValueError, TypeError, RecursionError):
        raise BloggerResponseError('초안 응답을 검증하지 못했습니다. 생성 여부를 직접 확인하고 재전송하지 마세요.') from None
    return DraftReceipt(data['id'], draft.blog_id, 'DRAFT', draft.revision, draft.request_sha256)


class BloggerDraftClient:
    """Preserve the session guards and claim the shared ledger before each POST."""
    def __init__(self, transport: DraftTransport | None = None, *, attempt_store=None):
        self._transport = GoogleDraftTransport() if transport is None else transport
        self._store = BloggerAttemptStore() if attempt_store is None else attempt_store
        self._attempts = {}
        self._lock = Lock()

    def attempt_state(self, draft):
        current = _checked(draft)
        try:
            status = self._store.status(current.request_sha256, current.blog_id)
        except AttemptStoreError as error:
            raise BloggerLedgerError(str(error)) from None
        with self._lock:
            return self._attempts.get(current.request_sha256, status)

    def create_draft(self, draft, *, approval=None, allow_network=False, access_token=None):
        current = _checked(draft)
        if (allow_network is not True or type(approval) is not DraftApproval
                or approval.reviewed_revision != current.revision
                or approval.request_sha256 != current.request_sha256):
            raise BloggerApprovalError('현재 버전의 승인과 명시적 외부 전송 허용이 필요합니다.')
        if (type(access_token) is not str or len(access_token) > 8192
                or re.fullmatch(r'[A-Za-z0-9._~+/\-]+=*', access_token) is None):
            raise BloggerAuthenticationError('유효한 OAuth 액세스 토큰이 필요합니다.')
        key = current.request_sha256
        with self._lock:
            if key in self._attempts:
                raise BloggerDuplicateError('이미 시도한 초안입니다. Blogger에서 결과를 확인하세요. 자동 재전송하지 않습니다.')
            if len(self._attempts) >= MAX_ATTEMPTS:
                raise BloggerDraftError('세션 전송 시도 한도에 도달했습니다. 기존 결과를 확인하세요.')
            try:
                attempt_id = self._store.claim(key, current.blog_id)
            except AttemptExists:
                raise BloggerDuplicateError('이미 원장에 기록된 요청입니다. Blogger에서 결과를 확인하세요.') from None
            except AttemptStoreError as error:
                raise BloggerLedgerError(str(error)) from None
            self._attempts[key] = 'in_flight'
        try:
            result = self._send(current, access_token)
        except BloggerUncertainError:
            self._finish(current, attempt_id, 'uncertain')
            raise
        except BloggerDraftError:
            self._finish(current, attempt_id, 'rejected')
            raise
        # Execution-control exceptions leave the committed in_flight row intact.
        self._finish(current, attempt_id, 'succeeded')
        return result

    def _finish(self, draft, attempt_id, state):
        try:
            self._store.finish(draft.request_sha256, draft.blog_id, attempt_id, state)
        except AttemptStoreError:
            with self._lock:
                self._attempts[draft.request_sha256] = 'uncertain'
            raise BloggerUncertainError('전송 결과를 원장에 기록하지 못했습니다. Blogger에서 먼저 확인하세요.') from None
        with self._lock:
            self._attempts[draft.request_sha256] = state

    def _send(self, draft, token):
        try:
            response = self._transport.post(draft.blog_id, draft.request_bytes, token)
        except Exception as failure:
            timeout = isinstance(failure, TimeoutError) or (
                isinstance(failure, URLError) and isinstance(failure.reason, TimeoutError))
            if timeout:
                raise BloggerTimeoutError('응답 확인 시간이 초과됐습니다. 생성됐을 수 있으므로 재전송하지 말고 확인하세요.') from None
            raise BloggerUncertainError('초안 전송 결과를 확인하지 못했습니다. 생성 여부를 직접 확인하고 재전송하지 마세요.') from None
        if type(response) is not HTTPResponse or type(response.status) is not int:
            raise BloggerResponseError('초안 응답 형식이 올바르지 않습니다. 생성 여부를 직접 확인하세요.')
        if response.status == 401:
            raise BloggerAuthenticationError('OAuth 인증에 실패했습니다. 토큰을 확인하세요.')
        if response.status == 403:
            raise BloggerPermissionError('대상 블로그에 초안을 작성할 권한이 없거나 API 사용이 제한되었습니다.')
        if 400 <= response.status < 500 and response.status not in (408, 409):
            raise BloggerRequestError('Blogger가 초안 요청을 거부했습니다. 자동 재전송하지 않습니다.')
        if response.status not in (200, 201):
            raise BloggerUncertainError('Blogger 초안 생성 여부가 불확정입니다. 자동 재전송하지 않습니다.')
        return _receipt(response, draft)
