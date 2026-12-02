"""Fixed Gemini wire format shared by the synthetic evaluator and the app."""

from hashlib import sha256
import json
from urllib import request

MODEL = 'gemini-3.5-flash-lite'
ENDPOINT = f'https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent'
MAX_RESPONSE_BYTES = 256 * 1024
TIMEOUT_SECONDS = 30
MISSING = object()
_JSON_TYPES = {dict:'object', list:'array', str:'string', bool:'boolean',
               int:'integer', float:'number', type(None):'null'}
_FINISH_REASONS = frozenset({'FINISH_REASON_UNSPECIFIED', 'MAX_TOKENS', 'SAFETY', 'RECITATION',
                            'LANGUAGE', 'OTHER', 'BLOCKLIST', 'PROHIBITED_CONTENT', 'SPII',
                            'MALFORMED_FUNCTION_CALL', 'UNEXPECTED_TOOL_CALL',
                            'TOO_MANY_TOOL_CALLS', 'MISSING_THOUGHT_SIGNATURE', 'MALFORMED_RESPONSE'})


class GeminiResponseIssue(ValueError):
    """Fixed diagnostic codes, field names, types and counts only."""

    def __init__(self, code, field, *, expected_type=None, value=MISSING, **counts):
        self.code = code
        self.details = {'field': field, **counts}
        if expected_type is not None:
            self.details['expected_type'] = expected_type
            self.details['actual_type'] = 'missing' if value is MISSING else _JSON_TYPES.get(type(value), 'other')
        super().__init__(code)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                      allow_nan=False).encode('utf-8')


def _schema(node, array_bounds):
    ignored = ('minLength', 'maxLength') if array_bounds else ('minLength', 'maxLength', 'minItems', 'maxItems')
    return {key: (_schema(value, array_bounds) if key == 'items' else
                  {name: _schema(field, array_bounds) for name, field in value.items()}
                  if key == 'properties' else value)
            for key, value in node.items()
                if key not in ignored}


def build_body(instructions, texts, output_limit, schema, *, array_bounds=False):
    return encoded(dict(
        systemInstruction=dict(parts=[dict(text=instructions)]),
        contents=[dict(role='user', parts=[dict(text=text) for text in texts])],
        generationConfig=dict(candidateCount=1, maxOutputTokens=output_limit,
                              responseMimeType='application/json',
                              responseJsonSchema=_schema(schema, array_bounds)),
    ))


def request_hash(body):
    return sha256(encoded(dict(endpoint=ENDPOINT, body=json.loads(body)))).hexdigest()


def bind_review_wire(prepared):
    contract = json.loads(prepared['body'])
    body = build_body(contract['instructions'], [encoded(prepared['input']).decode('utf-8')],
                      contract['max_output_tokens'], contract['text']['format']['schema'])
    revision = sha256(encoded(dict(request=request_hash(body), local=prepared['local_results']))).hexdigest()
    return dict(prepared, wire=body, request_revision=revision)


class GeminiHTTPBody(bytes):
    """Bounded response bytes with the status from the same response."""

    def __new__(cls, body, status):
        result = super().__new__(cls, body)
        result.status = status
        return result


def post_gemini(body, key):
    class NoRedirect(request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    req = request.Request(ENDPOINT, data=body, method='POST',
                          headers={'x-goog-api-key': key, 'Content-Type': 'application/json'})
    opener = request.build_opener(request.ProxyHandler({}), NoRedirect)
    with opener.open(req, timeout=TIMEOUT_SECONDS) as response:
        return GeminiHTTPBody(response.read(MAX_RESPONSE_BYTES + 1), response.status)


def decode(raw):
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError('Gemini response exceeded the size limit.')

    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError('Duplicate Gemini response key.')
        return value

    return json.loads(raw, object_pairs_hook=unique)


def response_text(response):
    feedback = response.get('promptFeedback')
    if type(feedback) is dict and feedback.get('blockReason'):
        raise GeminiResponseIssue('FINISH_REASON_INVALID', 'promptFeedback.blockReason',
                                  expected_type='unblocked', value=feedback['blockReason'])
    candidates = response.get('candidates', MISSING)
    if candidates is MISSING or candidates == []:
        raise GeminiResponseIssue('CANDIDATE_MISSING', 'candidates', expected_type='nonempty array',
                                  value=candidates, count=0)
    if type(candidates) is not list:
        raise GeminiResponseIssue('FIELD_TYPE_INVALID', 'candidates', expected_type='array', value=candidates)
    if len(candidates) != 1:
        raise GeminiResponseIssue('CANDIDATE_COUNT_INVALID', 'candidates', count=len(candidates), expected_count=1)
    candidate, = candidates
    if type(candidate) is not dict:
        raise GeminiResponseIssue('FIELD_TYPE_INVALID', 'candidates[]', expected_type='object', value=candidate)
    finish = candidate.get('finishReason', MISSING)
    if finish != 'STOP':
        reason = finish if type(finish) is str and finish in _FINISH_REASONS else 'UNRECOGNIZED'
        raise GeminiResponseIssue('FINISH_REASON_INVALID', 'candidates[].finishReason',
                                  expected_type='string', value=finish, expected_reason='STOP', finish_reason=reason)
    content = candidate.get('content', MISSING)
    if type(content) is not dict:
        raise GeminiResponseIssue('CONTENT_MISSING', 'candidates[].content', expected_type='object', value=content)
    if content.get('role', '') not in ('', 'model'):
        raise GeminiResponseIssue('CONTENT_PART_INVALID', 'candidates[].content.role',
                                  expected_type='model role', value=content['role'])
    parts = content.get('parts', MISSING)
    if type(parts) is not list or not parts:
        raise GeminiResponseIssue('CONTENT_MISSING', 'candidates[].content.parts',
                                  expected_type='nonempty array', value=parts)
    texts = []
    allowed = {'text': str, 'thought': bool, 'thoughtSignature': str, 'partMetadata': dict}
    for part in parts:
        if (type(part) is not dict or set(part) - allowed.keys() or
                type(part.get('text')) is not str or
                any(type(value) is not allowed[name] for name, value in part.items())):
            raise GeminiResponseIssue('CONTENT_PART_INVALID', 'candidates[].content.parts[]',
                                      expected_type='text part', value=part)
        if not part.get('thought', False):
            texts.append(part['text'])
    text = ''.join(texts)
    if not text.strip():
        raise GeminiResponseIssue('CONTENT_MISSING', 'candidates[].content.parts[].text',
                                  string_length=len(text))
    return text


def semantic_envelope(text):
    return encoded(dict(status='completed', output=[dict(
        type='message', role='assistant', status='completed',
        content=[dict(type='output_text', text=text)])]))
