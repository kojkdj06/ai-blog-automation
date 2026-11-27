"""Explicit one-shot AI review coordinator. No UI, persistence or editor mutation."""
import hmac
import json
import os
import re
import socket
from urllib import error
from ai_mode import legacy_openai_enabled

from claim_review import check_web_provenance
from semantic_review import build_request, parse_response, SemanticReviewError, SUPPORTED_MODELS
from openai_transport import post_response
from openai_budget import BudgetError, metered_post


class OpenAIReviewError(SemanticReviewError):
    pass


def prepare_review(review, draft, sources, title='', *, selections, context_radius=120, provenance_root=None):
    """Build current consent preview; no API calls or key reads.

    provenance_root=None means registration-text comparison without disk checks.
    A supplied root explicitly enables read-only checks for selected sources only.
    Never accepts a cached caller claim that a damaged source is intact.
    """
    model=os.environ.get('OPENAI_REVIEW_MODEL','')
    if model not in SUPPORTED_MODELS:
        raise OpenAIReviewError('OPENAI_REVIEW_MODEL이 없거나 문서상 지원이 확인되지 않은 모델입니다.')
    prepared=build_request(review,draft,sources,title,selections=selections,model=model,context_radius=context_radius,standard_tier=True)
    if provenance_root is not None:
        ids={c['source_id'] for s in prepared['input']['claims'] for c in s['candidates']}
        observed={s['source_id']:check_web_provenance(s,project_root=provenance_root)['status'] for s in sources if s['source_id'] in ids}
        prepared=build_request(review,draft,sources,title,selections=selections,model=model,
                               context_radius=context_radius,provenance=observed,standard_tier=True)
    return prepared


def validate_consent(prepared, *, allow_network=False, consent_revision=None):
    if (allow_network is not True or type(consent_revision) is not str or
            re.fullmatch('[0-9a-f]{64}',consent_revision) is None or
            not hmac.compare_digest(prepared['request_revision'],consent_revision)):
        raise OpenAIReviewError('현재 전송 내용·모델에 대한 명시적 동의가 필요합니다.')


def run_review(review, draft, sources, title='', *, selections, context_radius=120,
               allow_network=False, consent_revision=None, provenance_root=None, permit=None, dispatch_guard=None):
    """Rebuild request at execution, match consent, POST at most ONCE.

    Rebuild again before accepting a result, so in-flight source/model changes
    discard the result. 4C must also validate_result against current inputs before
    display/use. Repeated explicit invocations are new requests, not free retries.
    """
    try:
        if allow_network is not True:
            raise OpenAIReviewError('외부 전송 허용 없이 AI 의미 대조를 호출할 수 없습니다.')
        prepared=prepare_review(review,draft,sources,title,selections=selections,
                                context_radius=context_radius,provenance_root=provenance_root)
        validate_consent(prepared,allow_network=allow_network,consent_revision=consent_revision)
        if not prepared['input']['claims']:
            # No candidates: local insufficient-evidence results, zero API calls.
            data=dict(version=1,input_revision=prepared['input']['input_revision'],assessments=[],source_relations=[])
            raw=json.dumps(dict(status='completed',output=[dict(type='message',role='assistant',status='completed',
                                content=[dict(type='output_text',text=json.dumps(data))])])).encode()
        else:
            if not legacy_openai_enabled():
                raise OpenAIReviewError('무료 운영 모드에서 OpenAI 호출이 차단됩니다.')
            key=os.environ.get('OPENAI_API_KEY','').strip()
            if not key or '\r' in key or '\n' in key:
                raise OpenAIReviewError('환경변수 OPENAI_API_KEY를 안전하게 설정하세요.')
            raw=metered_post('review',prepared['body'],key,post_response,permit, dispatch_guard=dispatch_guard)
        result=parse_response(raw,prepared)
        current=prepare_review(review,draft,sources,title,selections=selections,
                               context_radius=context_radius,provenance_root=provenance_root)
        if current['request_revision']!=prepared['request_revision']:
            raise OpenAIReviewError('검토 중 입력 또는 모델이 변경되었습니다. 결과를 사용하지 않습니다.')
        return result
    except (TimeoutError,socket.timeout):
        raise OpenAIReviewError('AI 의미 대조 시간이 초과됐습니다. 자동 재시도하지 않습니다.') from None
    except error.URLError as failure:
        if isinstance(failure.reason,TimeoutError):
            raise OpenAIReviewError('AI 의미 대조 시간이 초과됐습니다. 자동 재시도하지 않습니다.') from None
        raise OpenAIReviewError('AI 의미 대조 연결에 실패했습니다. 자동 재시도하지 않습니다.') from None
    except BudgetError as failure:
        raise OpenAIReviewError(str(failure)) from None
    except SemanticReviewError:
        raise
    except Exception:
        raise OpenAIReviewError('AI 의미 대조 요청 또는 응답 처리에 실패했습니다. 자동 재시도하지 않습니다.') from None
