"""Fixed Gemini wire format shared by the synthetic evaluator and the app."""

import json
from urllib import request

MODEL = 'gemini-3.5-flash-lite'
ENDPOINT = f'https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent'
MAX_RESPONSE_BYTES = 256 * 1024
TIMEOUT_SECONDS = 30


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                      allow_nan=False).encode('utf-8')


def _schema(node):
    return {key: (_schema(value) if key == 'items' else
                  {name: _schema(field) for name, field in value.items()}
                  if key == 'properties' else value)
            for key, value in node.items()
            if key not in ('minLength', 'maxLength', 'minItems', 'maxItems')}


def build_body(instructions, texts, output_limit, schema):
    return encoded(dict(
        systemInstruction=dict(parts=[dict(text=instructions)]),
        contents=[dict(role='user', parts=[dict(text=text) for text in texts])],
        generationConfig=dict(candidateCount=1, maxOutputTokens=output_limit,
                              responseMimeType='application/json',
                              responseJsonSchema=_schema(schema)),
    ))


def post_gemini(body, key):
    class NoRedirect(request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    req = request.Request(ENDPOINT, data=body, method='POST',
                          headers={'x-goog-api-key': key, 'Content-Type': 'application/json'})
    opener = request.build_opener(request.ProxyHandler({}), NoRedirect)
    with opener.open(req, timeout=TIMEOUT_SECONDS) as response:
        return response.read(MAX_RESPONSE_BYTES + 1)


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
    candidate, = response['candidates']
    if response.get('promptFeedback', {}).get('blockReason') or candidate['finishReason'] != 'STOP':
        raise ValueError('Gemini response was blocked or incomplete.')
    content = candidate['content']
    if content['role'] != 'model' or not content['parts']:
        raise ValueError('Expected a Gemini model response.')
    parts = []
    for part in content['parts']:
        if set(part) == {'text', 'thought'} and part['thought'] is True and type(part['text']) is str:
            continue
        if set(part) != {'text'} or type(part['text']) is not str:
            raise ValueError('Unexpected Gemini output part.')
        parts.append(part['text'])
    if not parts:
        raise ValueError('Expected structured Gemini response text.')
    return ''.join(parts)


def semantic_envelope(text):
    return encoded(dict(status='completed', output=[dict(
        type='message', role='assistant', status='completed',
        content=[dict(type='output_text', text=text)])]))
