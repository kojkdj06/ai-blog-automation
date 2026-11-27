"""Free Gemini generation and semantic review for verified public sources."""

from contextlib import nullcontext
from dataclasses import dataclass
from hashlib import sha256
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from claim_review import check_web_provenance
from gemini_usage import GeminiError, configuration, ledger_path, reserve, settle, snapshot
from gemini_wire import ENDPOINT, MODEL, build_body, decode, encoded, post_gemini, response_text, semantic_envelope
from openai_writer import INSTRUCTIONS as DRAFT_INSTRUCTIONS
from semantic_review import build_request, parse_response
from writer import build_generation_input

GENERATION_MODE = 'Gemini 무료 API'
REVIEW_MODE = 'Gemini 무료 외부 전송'
PUBLIC_CONSENT = '전송 내용 전체가 공개 자료이며 개인정보·비공개 정보가 없고 외부 전송 권한을 확인했습니다.'
LIMITS = {'generation': 2000, 'review': 4000}
MAX_INPUT = 16000
SENSITIVE = re.compile(
    r'(?i)\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|\b\d{6}\s*[-–]?\s*[1-8]\d{6}\b'
    r'|(?<!\d)(?:\+82[- ]?)?(?:0?1[016789]|0[2-6]\d?)[ .-]\d{3,4}[ .-]\d{4}(?!\d)'
    r'|AIza[A-Za-z0-9_-]{20,}|\bsk-[A-Za-z0-9_-]{16,}|-----BEGIN .*PRIVATE KEY-----'
    r'|\b(?:bearer|api[_ -]?key|password|access[_ -]?token)\s*[:= ]\s*[A-Za-z0-9_-]{8,}'
    r'|개인정보|비공개|내부\s*(?:자료|문서|업무|전용)|대외비|기밀|주민등록번호|계좌번호'
    r'|[A-Za-z]:[\\/]|file://'
)
DRAFT_SCHEMA = dict(type='object', additionalProperties=False, required=['draft', 'source_ids'],
                    properties=dict(draft=dict(type='string'), source_ids=dict(type='array',
                                                                               items=dict(type='string'))))


@dataclass(frozen=True)
class Consent:
    request_id: str
    digest: str
    policy: str


def _policy(confirmed):
    key_hash = sha256(confirmed.key.encode('ascii')).hexdigest()
    return sha256(encoded([key_hash, confirmed.stamp.isoformat(), confirmed.limits])).hexdigest()


def _verify_public(root, sources):
    if any(urlsplit(row['url']).scheme != 'https'
           or check_web_provenance(row, project_root=root)['status'] != 'unchanged' for row in sources):
        raise GeminiError('원문이 검증된 HTTPS 공개 자료만 선택하세요. 직접 입력하거나 변경된 자료는 전송할 수 없습니다.')


def _sensitive(text):
    if SENSITIVE.search(text) or any(
        len(secret) >= 12 and secret in text for secret in
        (os.environ.get(name, '') for name in ('GEMINI_API_KEY', 'OPENAI_API_KEY', 'TAVILY_API_KEY'))
    ):
        raise GeminiError('전송 내용에서 개인정보·인증정보·비공개 자료 표시를 감지했습니다.')


def _body(kind, instructions, data, schema):
    text = encoded(data).decode('utf-8')
    _sensitive(text)
    body = build_body(instructions, [text], LIMITS[kind], schema)
    _input_reservation(body)
    return body


def _input_reservation(body):
    # UTF-8 wire size plus an allowance is a conservative local estimate, not a provider token count.
    estimate = len(body) + 1024
    if estimate > MAX_INPUT:
        raise GeminiError('Gemini 입력 상한을 초과했습니다. 출처·문맥 범위를 줄이세요.')
    return estimate


def request_hash(body):
    return sha256(encoded(dict(endpoint=ENDPOINT, body=json.loads(body)))).hexdigest()


def prepare_generation(topic, references, sources, *, root):
    if references.strip():
        raise GeminiError('확인되지 않은 참고 메모는 전송할 수 없습니다. 공개 원문을 선택하거나 수동 작성하세요.')
    data = build_generation_input(topic, '', sources)
    _verify_public(root, sources)
    instructions = (DRAFT_INSTRUCTIONS + ' JSON 객체의 draft에 초안만 작성하고 인용마다 [자료 ID: 실제 ID]를 넣으세요. '
                    'source_ids에는 draft에 사용한 자료 ID만 중복 없이 나열하세요.')
    return _body('generation', instructions, data, DRAFT_SCHEMA)


def prepare_review(review, draft, sources, title, *, selections, context_radius, root):
    prepared = build_request(review, draft, sources, title, model=MODEL, selections=selections,
                             context_radius=context_radius)
    ids = {c['source_id'] for claim in prepared['input']['claims'] for c in claim['candidates']}
    selected = [row for row in sources if row['source_id'] in ids]
    _verify_public(root, selected)
    if not ids:
        return prepared
    prepared = build_request(review, draft, sources, title, model=MODEL, selections=selections,
                             context_radius=context_radius, provenance=dict.fromkeys(ids, 'unchanged'))
    contract = json.loads(prepared['body'])
    body = _body('review', contract['instructions'], prepared['input'], contract['text']['format']['schema'])
    prepared['wire'] = body
    prepared['request_revision'] = sha256(encoded(dict(
        request=request_hash(body), local=prepared['local_results']))).hexdigest()
    return prepared


def quota_status():
    confirmed = configuration()
    daily, monthly, pending = snapshot(ledger_path())
    return (f'앱 사용량(미확정 포함) 오늘 {daily}/{confirmed.limits["rpd"]}건 · '
            f'이번 달 {monthly}/{confirmed.limits["requests_month"]}건 · 미확정 {pending}건')


def approve(body, request_id, *, public_confirmed):
    if public_confirmed is not True:
        raise GeminiError('전송 자료의 공개 여부와 전송 권한을 확인하세요.')
    confirmed = configuration()
    snapshot(ledger_path())
    return Consent(request_id, request_hash(body), _policy(confirmed))


def _dispatch(kind, body, consent, *, dispatch_guard, parse):
    confirmed = configuration()
    digest = request_hash(body)
    if not isinstance(consent, Consent) or consent.digest != digest or consent.policy != _policy(confirmed):
        raise GeminiError('현재 전송 요청과 무료 프로젝트 설정에 다시 동의하세요.')
    request_id = consent.request_id
    path = ledger_path()
    input_reserve = _input_reservation(body)
    with dispatch_guard() if dispatch_guard else nullcontext(True) as allowed:
        if not allowed:
            raise GeminiError('작업이 중단되어 Gemini 요청을 전송하지 않았습니다.')
        reserve(path, confirmed, purpose=kind, request_id=request_id, digest=digest,
                input_reserve=input_reserve, output_reserve=LIMITS[kind])
    usage = (None, None, None)
    over_limit = False
    try:
        response = decode(post_gemini(body, confirmed.key))
        stats = response['usageMetadata']
        usage = (stats['promptTokenCount'], stats.get('candidatesTokenCount', 0),
                 stats.get('thoughtsTokenCount', 0))
        if any(type(count) is not int or not 0 <= count <= 2**31 - 1 for count in usage):
            usage = (None, None, None)
            raise ValueError
        over_limit = usage[0] > input_reserve or sum(usage[1:]) > LIMITS[kind]
        if over_limit:
            raise ValueError
        text = response_text(response)
        _sensitive(text)
        if usage[0] == 0 or usage[1] == 0:
            raise ValueError
        result = parse(text)
    except HTTPError as response:
        status = response.code
        response.close()
        settle(path, request_id, 'rate_limited' if status == 429 else 'http_error')
        if status == 429:
            raise GeminiError('Gemini HTTP 429. 무료 한도를 확인하세요. 오늘 자동 재시도하지 않습니다.') from None
        if status in (401, 403):
            raise GeminiError('Gemini 인증 또는 접근 권한이 거부됐습니다.') from None
        raise GeminiError('Gemini HTTP 요청 실패. 시도 기록을 유지합니다.') from None
    except (OSError, URLError):
        settle(path, request_id, 'uncertain')
        raise GeminiError('Gemini 응답을 받지 못했습니다. 예약은 유지되며 자동 재시도하지 않습니다.') from None
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        if over_limit:
            settle(path, request_id, 'over_limit', usage)
            raise GeminiError('Gemini 사용량이 예약을 초과해 오늘의 요청을 중단했습니다.') from None
        settle(path, request_id, 'uncertain' if usage[0] is None else 'invalid_result', usage)
        raise GeminiError('Gemini 사용량 또는 응답 형식·인용을 확인할 수 없습니다. 결과를 반영하지 않았습니다.') from None
    settle(path, request_id, 'completed', usage)
    return result


def send_generation(body, consent, *, dispatch_guard=None):
    data = json.loads(json.loads(body)['contents'][0]['parts'][0]['text'])
    allowed = {row['source_id'] for row in data['evidence_excerpts']}

    def parse(text):
        result = decode(text)
        if type(result) is not dict or result.keys() != {'draft', 'source_ids'}:
            raise ValueError
        draft, ids = result['draft'], result['source_ids']
        if (type(draft) is not str or not draft.strip() or len(draft.encode('utf-8')) > 64 * 1024
                or type(ids) is not list or not ids or any(type(item) is not str for item in ids)
                or len(ids) != len(set(ids)) or not set(ids) <= allowed
                or set(re.findall(r'\[자료 ID: ([^\]\r\n]+)\]', draft)) != set(ids)):
            raise ValueError
        return draft.strip()

    return _dispatch('generation', body, consent, dispatch_guard=dispatch_guard, parse=parse)


def send_review(prepared, consent, *, dispatch_guard=None):
    def parse(text):
        return parse_response(semantic_envelope(text), prepared)

    if not prepared['input']['claims']:
        return parse(json.dumps(dict(version=1, input_revision=prepared['input']['input_revision'],
                                     assessments=[], source_relations=[])))
    return _dispatch('review', prepared['wire'], consent, dispatch_guard=dispatch_guard, parse=parse)
