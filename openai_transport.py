"""Minimal fixed-host Responses POST; no retries, logging, redirects or state."""
from urllib import request

MAX_RESPONSE_BYTES = 256 * 1024
TIMEOUT_SECONDS = 30


class OpenAITransportError(ValueError):
    pass


def post_response(body, key, *, max_response_bytes=MAX_RESPONSE_BYTES, timeout=TIMEOUT_SECONDS):
    class NoRedirect(request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    req = request.Request('https://api.openai.com/v1/responses', data=body,
                          headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'},
                          method='POST')
    with request.build_opener(NoRedirect).open(req, timeout=timeout) as response:
        raw = response.read(max_response_bytes + 1)
    if len(raw) > max_response_bytes:
        raise OpenAITransportError('AI 응답 크기 제한을 초과했습니다.')
    return raw
