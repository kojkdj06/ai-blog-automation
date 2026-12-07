"""Tavily 준비 어댑터. 기본 비활성, 원문 수집·사실 검증 없음."""
import hashlib
import hmac
import json
import os
import re
import socket
from contextlib import nullcontext
from pathlib import Path
from datetime import datetime
from urllib import request, error
from zoneinfo import ZoneInfo
from search_types import SearchResult
from search_budget import ApprovalError, CreditLedger, BudgetError


def configured_ledger_path(period):
    """키 없이 원장 경로만 설정합니다. 미지정 시 프로젝트 기준 월별 경로를 사용합니다."""
    root = Path(__file__).resolve().parent
    configured = os.environ.get('TAVILY_LEDGER_PATH', '').strip()
    if configured:
        path = Path(configured)
        if not path.is_absolute():
            path = root / path
    else:
        path = root / 'data' / 'private' / f'tavily_budget_{period}.sqlite3'
    path = path.resolve()
    os.environ['TAVILY_LEDGER_PATH'] = str(path)
    return path


USER_AGENT = 'AIBlogAutomation/3.1'
_TOKEN = re.compile(r'tvly-[A-Za-z0-9_\-]+|Bearer\s+\S+|[A-Za-z0-9_\-]{32,}')
_BODY_CHARS = 200


def error_body_excerpt(exc, key):
    """First 200 characters of an HTTP error body for diagnosis, one line, with the key and token-like strings hidden."""
    try:
        raw = exc.read(4096)
    except Exception:
        return ''
    text = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw or '')
    if key:
        text = text.replace(key, '[REDACTED]')
    text = _TOKEN.sub('[REDACTED]', text)
    return ' '.join(text.split())[:_BODY_CHARS]


class TavilyError(ValueError):
    def __init__(self, code, message):
        self.code=code
        super().__init__(message)


# Official-source preference (12/06: all five results were blogs/promo pages). include_domains_mode 'prefer'
# ranks these domains first but still returns other sites, so any public HTTPS page can still appear (방식 C).
# Suffix entries (go.kr …) are listed with explicit hosts in case the provider does not match subdomains.
PREFERRED_DOMAINS = ('go.kr', 'or.kr', 're.kr', 'gov.kr', 'korea.kr', 'kosis.kr', 'mois.go.kr', 'seoul.go.kr',
                     'kdi.re.kr', 'moef.go.kr', 'mohw.go.kr', 'molit.go.kr', 'moel.go.kr', 'msit.go.kr', 'mss.go.kr',
                     'fsc.go.kr', 'fss.or.kr', 'nts.go.kr', 'nps.or.kr', 'bok.or.kr', 'pipc.go.kr', 'law.go.kr')
# Personal blog, cafe and social platforms are left out of search results only; a URL from them can still be
# collected by typing it in (the collection policy is unchanged).
EXCLUDED_DOMAINS = ('blog.naver.com', 'm.blog.naver.com', 'cafe.naver.com', 'post.naver.com', 'tistory.com',
                    'brunch.co.kr', 'velog.io', 'medium.com', 'blogspot.com', 'wordpress.com', 'youtube.com',
                    'instagram.com', 'facebook.com')
MAX_RESULTS = 10  # basic depth is 1 credit per request whatever the result count (Tavily docs, 12/07)


def search_payload(topic):
    return dict(query=topic, search_depth='basic', auto_parameters=False, max_results=MAX_RESULTS,
                include_domains=list(PREFERRED_DOMAINS), include_domains_mode='prefer',
                exclude_domains=list(EXCLUDED_DOMAINS),
                include_answer=False, include_raw_content=False, include_images=False, include_usage=True)


def approval_binding(payload, work_id, key, work_version=None):
    encoded = json.dumps([work_id, work_version, payload, key], ensure_ascii=False, sort_keys=True).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def require_free_plan(key, period):
    fingerprint = hashlib.sha256(key.encode('utf-8')).hexdigest()
    if (os.environ.get('TAVILY_FREE_CONFIRMED_PERIOD') != period
            or not hmac.compare_digest(os.environ.get('TAVILY_FREE_KEY_SHA256', '').encode('utf-8'),
                                       fingerprint.encode('ascii'))):
        raise TavilyError('free_plan_unconfirmed',
                          '이 Tavily 키의 당월 무료 플랜과 종량제 비활성을 확인하세요.')


def live_search(payload, key, timeout=10, *, allow_network=False):
    if not allow_network or os.environ.get('TAVILY_ENABLE_NETWORK') != '1':
        raise TavilyError('disabled','실제 Tavily 요청은 기본 비활성화되어 있습니다.')
    require_free_plan(key, datetime.now(ZoneInfo('Asia/Seoul')).strftime('%Y-%m'))
    if type(payload) is not dict or payload != search_payload(payload.get('query')):
        raise TavilyError('invalid_query','승인된 Tavily Basic 검색 형식만 전송할 수 있습니다.')
    req=request.Request('https://api.tavily.com/search',data=json.dumps(payload).encode('utf-8'),
                        headers={'Authorization':'Bearer '+key,'Content-Type':'application/json','User-Agent':USER_AGENT},method='POST')
    # 인증 헤더가 다른 호스트로 전달되지 않게 redirect를 차단합니다.
    class NoRedirect(request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    with request.build_opener(NoRedirect).open(req,timeout=timeout) as response:
        return json.loads(response.read(2_000_001).decode('utf-8'))


def convert_response(data):
    if type(data) is not dict or type(data.get('results')) is not list:
        raise TavilyError('invalid_response','Tavily 응답의 results 목록이 올바르지 않습니다.')
    rows=[]
    now=datetime.now(ZoneInfo('Asia/Seoul')).isoformat()
    for item in data['results']:
        if type(item) is not dict or any(type(item.get(k)) is not str for k in ('title','url','content')):
            raise TavilyError('invalid_response','Tavily 결과의 제목·URL·검색 요약 형식이 올바르지 않습니다.')
        try:
            rows.append(SearchResult(source_id='tavily:'+hashlib.sha256(item['url'].encode()).hexdigest(),
                title=item['title'],url=item['url'],provider='tavily',source_type=None,
                published_at=None,collected_at=now,original_access_status='not_fetched',evidence=[],
                metadata={'mock':False,'summary':item['content'],'summary_kind':'search_snippet',
                          'verification_status':'insufficient'}))
        except ValueError:
            raise TavilyError('invalid_response','Tavily 결과 필드가 공통 자료 형식에 맞지 않습니다.') from None
    return rows


class TavilyProvider:
    def __init__(self, *, enabled=False, ledger=None, transport=None):
        self.enabled=enabled
        self.ledger=ledger
        self.transport=transport

    @classmethod
    def from_environment(cls):
        period=datetime.now(ZoneInfo('Asia/Seoul')).strftime('%Y-%m')
        path=configured_ledger_path(period)
        return cls(enabled=os.environ.get('TAVILY_ENABLE_NETWORK')=='1',
                   ledger=CreditLedger(path,period))

    def _credentials(self, topic):
        if not self.enabled:
            raise TavilyError('disabled','Tavily 실제 검색은 비활성 상태입니다. 외부 요청을 실행하지 않았습니다.')
        key=os.environ.get('TAVILY_API_KEY','').strip()
        if not key:
            raise TavilyError('missing_key','환경변수 TAVILY_API_KEY가 없어 요청을 차단했습니다.')
        if not isinstance(topic,str) or not topic.strip():
            raise TavilyError('invalid_query','검색 주제를 입력해 주세요.')
        from gemini_operating import check_topic  # same topic check as Gemini; local only, nothing is sent
        from gemini_usage import GeminiError
        try:
            check_topic(topic)
        except GeminiError:
            raise TavilyError('sensitive_query','검색어에 연락처·주민번호 형식·키·로컬 경로가 있어 전송하지 않았습니다.') from None
        if self.ledger is None:
            raise BudgetError('무료 예산 원장이 설정되지 않아 호출을 차단했습니다.')
        if self.transport is None:
            require_free_plan(key, datetime.now(ZoneInfo('Asia/Seoul')).strftime('%Y-%m'))
        return key

    def approve(self, topic, *, work_id, approval_id, work_version=None):
        key = self._credentials(topic)
        if not work_id or not approval_id:
            raise ApprovalError('현재 작업에 대한 명시적 승인이 필요합니다.')
        self.ledger.issue(approval_id, approval_binding(search_payload(topic), work_id, key, work_version))

    def search(self, topic, scenario=None, *, work_id=None, approval_id=None, work_version=None, dispatch_guard=None):
        key = self._credentials(topic)
        if not work_id or not approval_id:
            raise ApprovalError('실제 검색을 승인한 후 실행하세요.')
        payload = search_payload(topic)
        binding = approval_binding(payload, work_id, key, work_version)
        with (dispatch_guard() if dispatch_guard else nullcontext(True)) as allowed:
            if allowed:
                attempt_id = self.ledger.reserve(1, approval_id=approval_id, binding=binding)
            else:
                self.ledger.cancel_approval(approval_id, binding)
        if not allowed:
            raise TavilyError('stopped', '계획이 중단되어 호출을 시작하지 않았습니다. 검색하려면 새 승인이 필요합니다.')
        try:
            if self.transport is not None:
                data=self.transport(payload,key,10)
            else:
                data=live_search(payload,key,10,allow_network=True)
            # 응답이 비밀 값을 반사하더라도 UI·JSON으로 전달하지 않습니다.
            def scrub(value):
                if isinstance(value,str):
                    return value.replace(key,'[REDACTED]')
                if isinstance(value,list):
                    return [scrub(v) for v in value]
                if isinstance(value,dict):
                    return {k:scrub(v) for k,v in value.items()}
                return value
            data=scrub(data)
            rows=convert_response(data)
            usage = data.get('usage')
            if 'usage' not in data or (type(usage) is dict and 'credits' not in usage):
                raise TavilyError('usage_uncertain', '사용 크레딧을 확인하지 못했습니다. 예약량은 유지됩니다. '
                                  'Tavily 사용량을 확인하세요. 자동 재시도하지 않습니다.')
            actual = usage.get('credits') if type(usage) is dict else None
            if type(actual) is not int or actual < 0:
                raise TavilyError('invalid_response', '사용 크레딧이 불확실하여 예약량을 유지합니다. '
                                  'Tavily 사용량을 확인하세요. 자동 재시도하지 않습니다.')
            self.ledger.settle(attempt_id, actual, approval_id=approval_id)
            if actual > 1:
                raise TavilyError('unexpected_usage','예상보다 많은 사용량이 보고되었습니다. 원장 확인 후 다시 시도하세요.')
            return rows
        except error.HTTPError as exc:
            code={401:'authentication',403:'authentication',429:'rate_limit',432:'budget',433:'budget'}.get(exc.code,'http_error')
            message = {401: 'Tavily 키가 거부되었습니다(401). 대시보드에서 키를 확인하세요.',
                       403: 'Tavily 서버가 요청을 거부했습니다(403).'}.get(exc.code) or {
                'rate_limit':'Tavily HTTP 429: 호출 빈도 제한입니다. 자동 재시도하지 않습니다.',
                'budget':'Tavily 크레딧 한도 오류입니다.'}.get(code,'Tavily HTTP 요청 실패. 예약량은 유지됩니다.')
            detail = error_body_excerpt(exc, key)
            raise TavilyError(code, message + (' 응답: ' + detail if detail else '')) from None
        except (TimeoutError,socket.timeout):
            raise TavilyError('timeout','Tavily 요청 시간 초과. 사용 여부가 불명확하여 예약량을 유지합니다.') from None
        except error.URLError as exc:
            code='timeout' if isinstance(exc.reason,TimeoutError) else 'network'
            raise TavilyError(code,'Tavily 통신 실패. 예약량을 유지하며 자동 재시도하지 않습니다.') from None
        except (json.JSONDecodeError,UnicodeError):
            raise TavilyError('invalid_response','Tavily JSON 응답을 해석할 수 없습니다. 예약량을 유지합니다.') from None
        except TavilyError:
            raise
        except (OSError,ValueError,TypeError):
            raise TavilyError('request_error','검색 처리 실패. 민감 정보가 포함될 수 있어 원본 오류는 표시하지 않습니다.') from None
