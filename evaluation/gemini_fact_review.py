"""Gemini adapter for the approved five-case synthetic evaluation."""
import argparse
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import socket
from urllib import error, request

from evaluation.fact_review import prepare_case, read_json, validate_cases
from evaluation.review_worksheets import DATA
from openai_transport import MAX_RESPONSE_BYTES, TIMEOUT_SECONDS
from semantic_review import SUPPORTED_MODELS, parse_response


MODEL = 'gemini-3.5-flash-lite'
CASES = ('synthetic-01', 'synthetic-04', 'synthetic-06', 'synthetic-20', 'synthetic-37')
ENDPOINT = f'https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent'
DATASET_HASH = 'bd8e21503f4d0cc8cff15f9e0b21a861915a5690bd83c38d12bd28d63f1b7a5e'
APPROVAL_HASH = '761ae4c1b3a15b56a656f203524c1477a7f805014ed1fa3885ffc6d2d39c157b'
STATE_NAME = '.ai-blog-gemini-fact-review-pilot-v1'


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                      allow_nan=False).encode('utf-8')


def pinned_json(name, digest):
    raw = (DATA / name).read_bytes().replace(b'\r\n', b'\n')
    if sha256(raw).hexdigest() != digest:
        raise ValueError('Approved snapshot or approval record has changed.')
    return json.loads(raw)


def prepare(prepared_file, case_id, model=MODEL):
    if case_id not in CASES or model != MODEL:
        raise ValueError('Model or evaluation case is outside the pilot allowlist.')
    cases = {row['id']: row for row in validate_cases(
        pinned_json('fact_review_40_approved_v1.json', DATASET_HASH))}
    manifest = pinned_json('fact_review_40_approvals_v1.json', APPROVAL_HASH)
    row = cases[case_id]
    approval = manifest['cases'][case_id]
    if (row['source_type'] != 'synthetic' or manifest['dataset_sha256'] != DATASET_HASH
            or approval['user_approved'] is not True or approval['final_label'] != row['gold']):
        raise ValueError('Expected an approved synthetic case.')
    offline = read_json(prepared_file)
    if type(offline) is not dict or offline.keys() != cases.keys():
        raise ValueError('Prepared file must contain the approved 40 case IDs.')
    entry = offline[case_id]
    compatibility_model = entry['body']['model']
    if type(compatibility_model) is not str or compatibility_model not in SUPPORTED_MODELS:
        raise ValueError('Unsupported model in local prepared file.')
    baseline = prepare_case(row, compatibility_model)
    payload = json.loads(baseline['body'])
    if encoded(entry) != encoded(dict(body=payload, request_revision=baseline['request_revision'],
                                     local_results=baseline['local_results'])):
        raise ValueError('Local prepared request differs from regenerated request.')
    contents = payload['input'][0]['content']
    schema = payload['text']['format']['schema']
    # Reduce Gemini schema compilation complexity. The local validator keeps all bounds.
    def gemini_schema(node):
        return {key: (gemini_schema(value) if key == 'items' else
                      {name: gemini_schema(field) for name, field in value.items()}
                      if key == 'properties' else value)
                for key, value in node.items()
                if key not in ('minLength', 'maxLength', 'minItems', 'maxItems')}

    body = encoded(dict(
        systemInstruction=dict(parts=[dict(text=payload['instructions'])]),
        contents=[dict(role='user', parts=[dict(text=item['text']) for item in contents])],
        generationConfig=dict(candidateCount=1, maxOutputTokens=payload['max_output_tokens'],
                              responseMimeType='application/json',
                              responseJsonSchema=gemini_schema(schema)),
    ))
    # Approval binds the actual Gemini model endpoint as well as the body.
    digest = sha256(encoded(dict(endpoint=ENDPOINT, body=json.loads(body)))).hexdigest()
    return dict(case_id=case_id, model=model, baseline=baseline, body=body, request_sha256=digest)


def post_gemini(body, key):
    class NoRedirect(request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    req = request.Request(ENDPOINT, data=body, method='POST',
                          headers={'x-goog-api-key': key, 'Content-Type': 'application/json'})
    with request.build_opener(NoRedirect).open(req, timeout=TIMEOUT_SECONDS) as response:
        return response.read(MAX_RESPONSE_BYTES + 1)


def normalize(raw, prepared):
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError('Gemini response exceeded the size limit.')

    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError('Duplicate Gemini response key.')
        return value

    response = json.loads(raw, object_pairs_hook=unique)
    candidate, = response['candidates']
    if response.get('promptFeedback', {}).get('blockReason') or candidate['finishReason'] != 'STOP':
        raise ValueError('Gemini response was blocked or incomplete.')
    content = candidate['content']
    if content['role'] != 'model' or not content['parts']:
        raise ValueError('Expected a Gemini model response.')
    parts = []
    for part in content['parts']:
        if part.get('thought') is True:
            continue
        if set(part) != {'text'} or type(part['text']) is not str:
            raise ValueError('Unexpected Gemini output part.')
        parts.append(part['text'])
    if not parts:
        raise ValueError('Expected structured Gemini response text.')
    envelope = dict(status='completed', output=[dict(
        type='message', role='assistant', status='completed',
        content=[dict(type='output_text', text=''.join(parts))])])
    return parse_response(encoded(envelope), prepared['baseline'])


def write_new(path, raw):
    with path.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def approval_phrase(prepared):
    return f"APPROVE FREE {prepared['case_id']} {prepared['request_sha256']}"


def http_diagnostic(exc):
    # Never retain provider messages, headers, metadata, or raw error bodies.
    diagnostic = dict(http_status=exc.code, error_type='http_error')
    try:
        limit = 8192
        with exc:
            raw = exc.read(limit + 1)
        if len(raw) > limit:
            return diagnostic
        payload = json.loads(raw)
    except (OSError, ValueError, AttributeError, RecursionError):
        return diagnostic
    if not isinstance(payload, dict) or not isinstance(payload.get('error'), dict):
        return diagnostic
    details = payload['error']
    status = details.get('status')
    if status in ('INVALID_ARGUMENT', 'FAILED_PRECONDITION', 'UNAUTHENTICATED',
                  'PERMISSION_DENIED', 'NOT_FOUND', 'RESOURCE_EXHAUSTED', 'UNAVAILABLE'):
        diagnostic['error_type'] = status
    entries = details.get('details')
    if not isinstance(entries, list):
        return diagnostic
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if (entry.get('@type') == 'type.googleapis.com/google.rpc.ErrorInfo'
                and entry.get('domain') == 'googleapis.com'
                and entry.get('reason') in ('API_KEY_INVALID', 'API_KEY_SERVICE_BLOCKED',
                                            'SERVICE_DISABLED', 'RATE_LIMIT_EXCEEDED')):
            diagnostic['provider_reason'] = entry['reason']
        if entry.get('@type') == 'type.googleapis.com/google.rpc.BadRequest':
            diagnostic['bad_request_details'] = True
    return diagnostic


def send(state, prepared, *, free_tier_confirmed, consent, key, transport=None):
    if free_tier_confirmed is not True or consent != approval_phrase(prepared):
        raise ValueError('Explicit free-tier verification and request approval are required.')
    if (prepared['case_id'] not in CASES or prepared['model'] != MODEL
            or sha256(encoded(dict(endpoint=ENDPOINT, body=json.loads(prepared['body'])))).hexdigest()
            != prepared['request_sha256']):
        raise ValueError('Gemini request identity mismatch.')
    if re.fullmatch(r'[A-Za-z0-9_-]+', key) is None:
        raise ValueError('Set GEMINI_API_KEY in the environment.')
    state.mkdir(exist_ok=True)
    stem = state / prepared['case_id']
    write_new(stem.with_suffix('.attempt.json'), encoded(dict(
        model=MODEL, request_sha256=prepared['request_sha256'], free_tier_user_confirmed=True,
        scoring_compatibility_model=json.loads(prepared['baseline']['body'])['model'])))
    try:
        raw = (transport or post_gemini)(prepared['body'], key)
        if len(raw) > MAX_RESPONSE_BYTES or key.encode() in raw:
            raise ValueError('Response cannot be safely stored.')
        write_new(stem.with_suffix('.response.bin'), raw)
        result = normalize(raw, prepared)
        write_new(stem.with_suffix('.result.json'), encoded({prepared['case_id']: result}))
    except error.HTTPError as exc:
        diagnostic = http_diagnostic(exc)
        message = f"Gemini HTTP {diagnostic['http_status']} ({diagnostic['error_type']})."
        try:
            write_new(stem.with_suffix('.error.json'), encoded(diagnostic))
        except OSError:
            message += ' Sanitized diagnostic could not be saved.'
    except (TimeoutError, socket.timeout):
        message = 'Gemini request timed out. Server outcome is unknown.'
    except error.URLError as exc:
        message = ('Gemini request timed out. Server outcome is unknown.'
                   if isinstance(exc.reason, TimeoutError) else 'Gemini transport error.')
    except Exception:
        message = 'Gemini response could not be stored or validated.'
    else:
        return
    raise ValueError(message + ' Attempt consumed. Do not retry.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('preview', 'send'))
    parser.add_argument('prepared', type=Path)
    parser.add_argument('--case', required=True, choices=CASES)
    parser.add_argument('--model', default=MODEL, choices=(MODEL,))
    parser.add_argument('--free-tier-confirmed', action='store_true',
                        help='Confirm model eligibility and that the AI Studio project has no paid billing')
    args = parser.parse_args()
    try:
        prepared = prepare(args.prepared, args.case, args.model)
        print(f"{args.case} | {MODEL} | SHA-256 {prepared['request_sha256']}")
        print('Free tier: ' + ('user-confirmed; account not verified by tool'
                              if args.free_tier_confirmed else 'unconfirmed'))
        print('Free-tier data may be used for product improvement. Synthetic data only.')
        print(prepared['body'].decode('utf-8'))
        if args.mode == 'send':
            if not args.free_tier_confirmed:
                raise ValueError('Verify free-tier eligibility and disable paid billing before sending.')
            consent = input(f'Enter {approval_phrase(prepared)} to send once: ')
            send(Path.home() / STATE_NAME, prepared, free_tier_confirmed=True, consent=consent,
                 key=os.environ.get('GEMINI_API_KEY', ''))
            print('Validated result saved.')
    except (ValueError, OSError, KeyError, TypeError, EOFError, AttributeError) as exc:
        parser.exit(2, f'Gemini pilot stopped: {exc}\n')


if __name__ == '__main__':
    main()
