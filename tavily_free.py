"""자료 찾기: Tavily 무료 검색의 앱 내부 한도·가용성·후보 정리 (순수 로컬 로직, 네트워크 없음).

검색 1회 = basic depth 1크레딧. 월 원장은 %LOCALAPPDATA% 아래(저장소·data 밖)에 두며, 기존 search_budget의
"무료 총량의 80%까지만 사용" 보호 규칙을 그대로 쓴다. 총량 125 → 사용 가능 100크레딧 = 월 100회 검색.
검색 결과의 요약문(content)은 화면 안내용일 뿐 원고 근거가 아니다. 근거는 수집한 원문뿐이다.
"""
from datetime import datetime
import hashlib
import hmac
import os
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from search_budget import BudgetError, CreditLedger
from tavily_provider import configured_ledger_path
from web_batch import PUBLISHERS

MONTHLY_SEARCHES = 100
LEDGER_TOTAL = MONTHLY_SEARCHES * 100 // 80  # the ledger allows 80% of the total
MAX_CANDIDATES = 8
STORE_FOLDER = 'tavily-free-v1'
# The [공식] label and default check. Only .go.kr is official by suffix: .or.kr and .re.kr are also used by private
# associations and companies (consultant.re.kr, webzine.kacta.or.kr …), so those count only when listed below.
# This changes the label alone; the search request and the collection policy are unchanged.
OFFICIAL_SUFFIXES = ('.go.kr',)
PUBLIC_INSTITUTION_HOSTS = (
    # public corporations and agencies on .or.kr
    'nhis.or.kr', 'hira.or.kr', 'kisa.or.kr', 'nia.or.kr', 'keis.or.kr', 'kosha.or.kr', 'lh.or.kr', 'kotra.or.kr',
    # government-funded research institutes on .re.kr
    'kiet.re.kr', 'krihs.re.kr', 'kipf.re.kr', 'kli.re.kr', 'stepi.re.kr', 'kisdi.re.kr', 'kei.re.kr',
    'kihasa.re.kr', 'kicce.re.kr', 'kwdi.re.kr', 'nypi.re.kr', 'krivet.re.kr', 'kiep.go.kr',
)
OFFICIAL_HOSTS = (tuple(domain for domain in PUBLISHERS if domain != 'wikipedia.org') + ('kosis.kr',)
                  + PUBLIC_INSTITUTION_HOSTS)
SUMMARY_CHARS = 90


def period_now():
    return datetime.now(ZoneInfo('Asia/Seoul')).strftime('%Y-%m')


def availability(period=None):
    """(ok, reason). The button is enabled only with a key, the network switch and this month's free-plan check."""
    period = period or period_now()
    key = os.environ.get('TAVILY_API_KEY', '').strip()
    if not key:
        return False, 'Tavily 키가 없어 자료 찾기를 쓸 수 없습니다. 실행 파일에서 키를 입력하면 켜집니다. 직접 URL 수집은 그대로 쓸 수 있습니다.'
    if os.environ.get('TAVILY_ENABLE_NETWORK') != '1':
        return False, 'Tavily 검색이 이 실행에서 꺼져 있습니다. Gemini 무료 실행 파일에서 Tavily 키를 입력해 다시 실행하세요.'
    fingerprint = hashlib.sha256(key.encode('utf-8')).hexdigest()
    if (os.environ.get('TAVILY_FREE_CONFIRMED_PERIOD') != period
            or not hmac.compare_digest(os.environ.get('TAVILY_FREE_KEY_SHA256', '').encode('utf-8'),
                                       fingerprint.encode('ascii'))):
        return False, '이번 달 Tavily 무료 요금제 확인이 없습니다. 실행 파일을 다시 실행해 y를 입력하세요.'
    return True, ''


def ledger_path(period=None):
    return configured_ledger_path(period or period_now())


def _inside(path, folder):
    try:
        Path(path).resolve().relative_to(Path(folder).resolve())
    except ValueError:
        return False
    return True


def ensure_ledger(project_root, period=None):
    """The month's ledger, created with the app's own limit when it does not exist yet.

    Only a file named tavily_budget_<period>.sqlite3 inside a "tavily-free-v1" folder that lies outside the
    project folder (and so outside data/) is ever created; any other configured path is left alone.
    """
    period = period or period_now()
    path = ledger_path(period)
    if not path.is_file():
        if (path.name != f'tavily_budget_{period}.sqlite3' or path.parent.name != STORE_FOLDER
                or _inside(path, project_root)):
            raise BudgetError('무료 사용량 원장 위치가 올바르지 않아 자동으로 만들지 않았습니다.')
        path.parent.mkdir(parents=True, exist_ok=True)
        CreditLedger.initialize(path, period, LEDGER_TOTAL)
    return CreditLedger(path, period)


def usage(project_root, period=None):
    """(searches used this month incl. reserved, monthly limit). A missing ledger counts as 0 and is not created."""
    period = period or period_now()
    path = ledger_path(period)
    if not path.is_file():
        return 0, MONTHLY_SEARCHES
    try:
        stats = CreditLedger(path, period).stats()
    except BudgetError:
        return 0, MONTHLY_SEARCHES
    return stats['used_credits'] + stats['reserved_credits'], MONTHLY_SEARCHES


def host_of(url):
    return (urlsplit(url or '').hostname or '').lower().rstrip('.')


def is_official(url):
    host = host_of(url)
    return bool(host) and (host.endswith(OFFICIAL_SUFFIXES) or any(
        host == domain or host.endswith('.' + domain) for domain in OFFICIAL_HOSTS))


def candidates(results):
    """At most MAX_CANDIDATES HTTPS results, official institution domains first (search order kept inside each group)."""
    rows, seen = [], set()
    for result in results:
        url = getattr(result, 'url', None) or ''
        parts = urlsplit(url)
        if parts.scheme != 'https' or not parts.hostname or url in seen:
            continue
        seen.add(url)
        summary = ' '.join(str((getattr(result, 'metadata', None) or {}).get('summary') or '').split())
        rows.append(dict(title=' '.join(result.title.split()), url=url, site=host_of(url),
                         summary=summary[:SUMMARY_CHARS] + ('…' if len(summary) > SUMMARY_CHARS else ''),
                         official=is_official(url)))
    rows.sort(key=lambda row: not row['official'])  # stable: search order is kept within each group
    return rows[:MAX_CANDIDATES]
