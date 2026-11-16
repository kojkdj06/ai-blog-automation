"""Fixed Blogger draft-insert transport. No OAuth flow, redirects or retries."""
from dataclasses import dataclass, field
import re
from typing import Protocol
from urllib import error, request

MAX_RESPONSE_BYTES = 256 * 1024
TIMEOUT_SECONDS = 30
BLOGGER_SCOPE = 'https://www.googleapis.com/auth/blogger'


def draft_endpoint(blog_id):
    # Application policy: current Blogger numeric IDs only, never a path/URL.
    if type(blog_id) is not str or re.fullmatch(r'[0-9]{1,32}', blog_id) is None:
        raise ValueError('블로그 ID 형식이 올바르지 않습니다.')
    return f'https://www.googleapis.com/blogger/v3/blogs/{blog_id}/posts?isDraft=true'


@dataclass(frozen=True)
class HTTPResponse:
    status: int
    body: bytes = field(repr=False)


class DraftTransport(Protocol):
    def post(self, blog_id: str, body: bytes, access_token: str) -> HTTPResponse:
        """One attempt; implementations must not retry or log credentials/content."""


class GoogleDraftTransport:
    def post(self, blog_id, body, access_token):
        class NoRedirect(request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None

        req = request.Request(draft_endpoint(blog_id), data=body, method='POST', headers={
            'Authorization': 'Bearer ' + access_token,
            'Content-Type': 'application/json; charset=utf-8',
            'Accept': 'application/json',
        })
        try:
            with request.build_opener(NoRedirect).open(req, timeout=TIMEOUT_SECONDS) as response:
                return HTTPResponse(response.status, response.read(MAX_RESPONSE_BYTES + 1))
        except error.HTTPError as failure:
            # Do not read/return Google error bodies, URLs or authentication headers.
            code = failure.code
            failure.close()
            return HTTPResponse(code, b'')
