"""Read-only Blogger authorship catalog. Returned URLs are never requested."""
from dataclasses import dataclass
import json
from urllib import error, request
from urllib.parse import urlencode, urlsplit

from blogger_transport import HTTPResponse, MAX_RESPONSE_BYTES, TIMEOUT_SECONDS, draft_endpoint

MAX_BLOGS = 100
BLOGS_ENDPOINT = ('https://www.googleapis.com/blogger/v3/users/self/blogs?'
                  + urlencode({'view': 'AUTHOR', 'fields': 'kind,items(id,name,url)'}))


class BloggerBlogsError(ValueError):
    pass


class BloggerBlogsAuthenticationError(BloggerBlogsError):
    pass


class BloggerBlogsPermissionError(BloggerBlogsError):
    pass


class BloggerBlogsNetworkError(BloggerBlogsError):
    pass


class BloggerBlogsResponseError(BloggerBlogsError):
    pass


@dataclass(frozen=True)
class Blog:
    blog_id: str
    name: str
    url: str


@dataclass(frozen=True)
class BlogSelection:
    catalog_id: str
    blog_id: str


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def parse_blogs(response):
    """Validate the complete response or fail; never keep a partial catalog."""
    if type(response) is not HTTPResponse or type(response.status) is not int:
        raise BloggerBlogsResponseError('블로그 목록 응답 형식이 올바르지 않습니다.')
    if response.status == 401:
        raise BloggerBlogsAuthenticationError('Google 인증이 만료되었거나 거부되었습니다. 다시 연결하세요.')
    if response.status == 403:
        raise BloggerBlogsPermissionError('블로그 조회 권한 또는 API 설정을 확인하세요.')
    if response.status != 200:
        raise BloggerBlogsNetworkError('블로그 목록을 조회하지 못했습니다. 자동 재시도하지 않습니다.')
    try:
        if type(response.body) is not bytes or len(response.body) > MAX_RESPONSE_BYTES:
            raise ValueError()
        data = json.loads(response.body, object_pairs_hook=_unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if type(data) is not dict or data.get('kind') != 'blogger#blogList':
            raise ValueError()
        rows = data.get('items', [])
        if type(rows) is not list or len(rows) > MAX_BLOGS or data.get('nextPageToken'):
            raise ValueError()
        result, ids = [], set()
        for row in rows:
            if type(row) is not dict:
                raise ValueError()
            blog_id, name, url = row.get('id'), row.get('name'), row.get('url')
            draft_endpoint(blog_id)  # Same numeric-ID policy as the draft client.
            if blog_id in ids or type(name) is not str or not name.strip() or len(name) > 500:
                raise ValueError()
            if (type(url) is not str or len(url) > 4096
                    or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)
                    or '\\' in url
                    or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in name + url)):
                raise ValueError()
            parts = urlsplit(url)
            if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password:
                raise ValueError()
            parts.port
            ids.add(blog_id)
            result.append(Blog(blog_id, name, url))
    except (ValueError, TypeError, RecursionError):
        raise BloggerBlogsResponseError('블로그 목록의 ID·이름·URL 또는 응답 크기를 검증하지 못했습니다.') from None
    return tuple(result)


class GoogleBlogsTransport:
    def get(self, access_token):
        class NoRedirect(request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None

        req = request.Request(BLOGS_ENDPOINT, method='GET', headers={
            'Authorization': 'Bearer ' + access_token, 'Accept': 'application/json'})
        try:
            with request.build_opener(NoRedirect).open(req, timeout=TIMEOUT_SECONDS) as response:
                return HTTPResponse(response.status, response.read(MAX_RESPONSE_BYTES + 1))
        except error.HTTPError as failure:
            code = failure.code
            failure.close()
            return HTTPResponse(code, b'')
