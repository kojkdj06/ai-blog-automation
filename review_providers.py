"""구독 AI 근거 대조 공급자 목록(코드에 고정). 외부 호출·파일 쓰기 없음.

공급자마다 다섯 가지만 따로 정한다: 실행 명령, 로그인 확인, API 키 차단, 약관 확인 상태, 결과 꺼내기.
대조 요청 만들기(semantic_review.build_request)·결과 검사(parse_response)·원장·화면은 모든 공급자가 같이 쓴다.

- 목록은 PROVIDERS 하나뿐이다. 설정 파일·환경변수로 새 프로그램을 추가할 수 없다.
- 약관 상태가 'unverified'인 공급자는 visible()에 나오지 않는다(화면·실행 모두 불가).
- 한 번에 하나만 쓴다. 실패해도 다른 공급자·API 키로 자동 전환하지 않는다(전환 코드 자체가 없음).
"""
from dataclasses import dataclass
import json
import os

TERMS_CONFIRMED, TERMS_GRAY, TERMS_UNVERIFIED = 'confirmed', 'gray', 'unverified'

# CLI에 넘기는 환경변수는 이 목록만(허용 목록). API 키·토큰·다른 공급자 설정·프록시 우회 변수는 원천적으로 빠진다.
BASE_ENV = ('PATH', 'PATHEXT', 'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'COMSPEC', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH',
            'HOME', 'APPDATA', 'LOCALAPPDATA', 'PROGRAMDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'TEMP', 'TMP',
            'USERNAME', 'LANG', 'LC_ALL', 'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'OS')


class ProviderError(ValueError):
    """화면에 그대로 보여 줄 수 있는 고정 문구. 원격 응답 본문을 담지 않는다."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Terms:
    status: str
    checked_on: str
    sources: tuple
    note: str


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    recipient: str          # 화면의 "받는 곳"
    vendor: str             # 원고를 쓴 AI와 같은 회사인지 비교할 때 쓴다
    executable: str
    request_model: str      # build_request에 넘기는 기록용 이름(API 모델 아님)
    ledger_name: str        # %LOCALAPPDATA%\\AIBlogAutomation\\<ledger_name>\\usage.sqlite3
    terms: Terms
    keep_env: tuple         # BASE_ENV 외에 넘길 변수(값은 사용자 환경 그대로)
    set_env: tuple          # 항상 이 값으로 덮어쓸 변수
    forbidden_args: tuple

    def environment(self, source=None):
        """허용 목록만 남긴 환경. 대소문자가 다른 Windows 변수 이름도 같은 이름으로 본다."""
        source = os.environ if source is None else source
        wanted = {name.upper() for name in BASE_ENV + self.keep_env}
        env = {name: value for name, value in source.items() if name.upper() in wanted}
        env.update(self.set_env)
        return env

    def check_args(self, args):
        if any(arg in self.forbidden_args for arg in args):
            raise ProviderError('FORBIDDEN_ARGUMENT', '허용되지 않은 실행 옵션이 들어 있어 실행하지 않았습니다.')
        return args


# --- Claude Code CLI (구독 로그인) -------------------------------------------------------------------------------
# 공식 문서(2026-12-13 확인):
#   https://code.claude.com/docs/en/authentication  인증 우선순위: 클라우드 공급자 변수 > ANTHROPIC_AUTH_TOKEN >
#     ANTHROPIC_API_KEY(-p에서는 항상 사용) > apiKeyHelper > CLAUDE_CODE_OAUTH_TOKEN > 프로필 > 구독 로그인.
#   https://code.claude.com/docs/en/cli-reference  `claude auth status` JSON의 authMethod는 none, claude.ai,
#     oauth_token, api_key, api_key_helper, third_party 중 하나.
#   https://code.claude.com/docs/en/headless  --bare는 구독 로그인을 쓰지 않음. --json-schema 결과는 structured_output.
#   https://code.claude.com/docs/en/errors  CLAUDE_CODE_MAX_RETRIES로 재시도 횟수 조절(기본 10).
#   https://code.claude.com/docs/en/env-vars  CLAUDE_CODE_DISABLE_CLAUDE_MDS=1: 사용자·프로젝트·자동 메모리 CLAUDE.md를
#     context에 넣지 않음. CLAUDE_CODE_DISABLE_AUTO_MEMORY=1: 자동 메모리를 만들지도 읽지도 않음(2026-12-13 재확인).
#     CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1: 자동 업데이트·사용 통계·오류 보고 등 부가 통신을 끔(2026-12-26 확인).
#   https://code.claude.com/docs/en/debug-your-config  안전 모드(--safe-mode, CLAUDE_CODE_SAFE_MODE): CLAUDE.md·스킬·플러그인·
#     훅·MCP 서버를 모두 끄고 로그인은 그대로 씀(2026-12-26 확인). 환경변수로 켜면 이 옵션을 모르는 옛 버전에서도 오류가 나지 않는다.
#   https://support.claude.com/en/articles/15036540  claude -p는 구독으로 로그인했으면 구독 사용량에서 나감(2026-12-26 재확인).
CLAUDE_TERMS = Terms(
    status=TERMS_GRAY, checked_on='2026-12-26',
    sources=('https://code.claude.com/docs/en/legal-and-compliance', 'https://www.anthropic.com/legal/consumer-terms',
             'https://code.claude.com/docs/en/authentication'),
    note='본인 PC·본인 구독·수정하지 않은 공식 claude 프로그램을, 본인이 버튼을 누를 때만 글 1편 분량(문장 3개씩 몇 차례) 호출. '
         '본인 앱이 대신 호출하는 경우를 직접 허용한 문구는 없음(회색). 배포·타인 요청 대행은 이 판단에 들어 있지 않고, 무인 실행(하루 1편 자동 초안)에는 쓰지 않음.')
CLAUDE_MODEL_ALIAS = 'sonnet'  # 구독 사용량을 아끼려는 선택. 바꾸려면 코드에서만.
CLAUDE_TIMEOUT_SECONDS = 180
CLAUDE_MAX_BUDGET_USD = '0.50'  # 이중 안전장치: CLI가 추정한 사용액이 이 값에 닿으면 멈춘다(구독에서는 청구액이 아니라 추정치)

CLAUDE_CLI = Provider(
    key='claude_cli', label='Claude 구독 (Claude Code CLI)', recipient='Anthropic (Claude 구독)', vendor='anthropic',
    executable='claude', request_model='claude-cli-subscription', ledger_name='claude-review-v1', terms=CLAUDE_TERMS,
    # CLAUDE_CONFIG_DIR: 사용자가 로그인 폴더를 따로 쓰는 경우. 로그인 방식은 실행 직전 auth status로 다시 확인한다.
    keep_env=('CLAUDE_CONFIG_DIR',),
    # 재시도 0회(앱 규칙: 자동 재시도 금지). 0이 '재시도 없음'으로 동작하는지는 실제 실행에서 확인 필요.
    # 답의 형식이 틀리면 CLI가 같은 실행 안에서 다시 묻는 횟수(기본 5회). 0을 받아들이는지 공식 문서에서 확인하지 못해(12/26) 1로 둔다.
    # CLAUDE.md·자동 메모리 끔: 동의 화면에 보여 준 내용 밖의 개인 메모(사용자 전역 CLAUDE.md 등)가 함께 나가지 않게.
    set_env=(('CLAUDE_CODE_MAX_RETRIES', '0'), ('MAX_STRUCTURED_OUTPUT_RETRIES', '1'), ('DISABLE_AUTOUPDATER', '1'), ('DISABLE_TELEMETRY', '1'),
             ('CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC', '1'), ('CLAUDE_CODE_SAFE_MODE', '1'),
             ('CLAUDE_CODE_DISABLE_CLAUDE_MDS', '1'), ('CLAUDE_CODE_DISABLE_AUTO_MEMORY', '1')),
    forbidden_args=('--bare', '--dangerously-skip-permissions', '--allow-dangerously-skip-permissions',
                    '--continue', '--resume', '--add-dir', '--mcp-config', '--plugin-dir', '--settings'))


def claude_login_args():
    return ['auth', 'status', '--json']


def claude_login_ok(stdout):
    """구독 로그인(claude.ai, Anthropic 직접)일 때만 통과. 그 밖의 모든 방식(API 키·토큰·클라우드 공급자)은 차단."""
    try:
        status = json.loads(stdout)
    except (ValueError, TypeError):
        raise ProviderError('LOGIN_UNKNOWN', 'Claude 로그인 상태를 읽지 못했습니다. 집 PC에서 claude auth status로 확인하세요.') from None
    if type(status) is not dict or status.get('loggedIn') is not True:
        raise ProviderError('LOGIN_REQUIRED', 'Claude에 로그인되어 있지 않습니다. 명령 창에서 claude auth login으로 '
                                              'Claude 구독 계정에 로그인한 뒤 다시 시도하세요.')
    if status.get('authMethod') != 'claude.ai' or status.get('apiProvider', 'firstParty') != 'firstParty':
        raise ProviderError('LOGIN_NOT_SUBSCRIPTION', 'Claude가 구독 로그인이 아닌 방식(API 키·토큰·다른 공급자)으로 '
                                                      '설정되어 있어 과금 위험 때문에 실행하지 않았습니다.')
    return True


def claude_run_args(schema, system_prompt):
    """도구 전부 끔, MCP 끔, 대화 저장 안 함, 정해진 JSON 형식. 질문 본문은 표준 입력으로 넘긴다."""
    return ['-p', '--output-format', 'json', '--json-schema', json.dumps(schema, ensure_ascii=False, separators=(',', ':')),
            '--system-prompt', system_prompt, '--tools', '', '--strict-mcp-config', '--disallowedTools', 'mcp__*',
            '--no-session-persistence', '--disable-slash-commands', '--max-budget-usd', CLAUDE_MAX_BUDGET_USD,
            '--model', CLAUDE_MODEL_ALIAS]


def claude_extract(stdout):
    """CLI JSON 출력에서 structured_output만 꺼내 JSON 문자열로 돌려준다. 그 밖의 칸(비용 추정 등)은 쓰지 않는다."""
    try:
        data = json.loads(stdout)
    except (ValueError, TypeError):
        raise ProviderError('OUTPUT_JSON', 'Claude 응답 형식을 읽지 못했습니다(CLI 출력이 JSON이 아님).') from None
    if type(data) is not dict or data.get('type') != 'result':
        raise ProviderError('OUTPUT_SHAPE', 'Claude 응답 형식이 예상과 다릅니다.')
    if data.get('subtype') == 'error_max_structured_output_retries':
        raise ProviderError('OUTPUT_MISSING', 'Claude가 정해진 형식의 결과를 만들지 못했습니다.')
    if data.get('is_error') is not False or data.get('subtype') != 'success':
        raise ProviderError('OUTPUT_ERROR', 'Claude가 결과 대신 오류로 끝났습니다(로그인 만료·사용량 한도·일시 오류 등).')
    value = data.get('structured_output')
    if type(value) is not dict:
        raise ProviderError('OUTPUT_MISSING', 'Claude 응답에 정해진 형식의 결과가 없습니다(거절했거나 형식을 지키지 못함).')
    return json.dumps(value, ensure_ascii=False)


RUNNERS = {
    'claude_cli': dict(login_args=claude_login_args, login_ok=claude_login_ok, run_args=claude_run_args,
                       extract=claude_extract, timeout=CLAUDE_TIMEOUT_SECONDS),
}
PROVIDERS = (CLAUDE_CLI,)


def visible(providers=None):
    """화면·실행에 쓸 수 있는 공급자: 약관 상태가 미확인이 아니고 실행 방법이 코드에 있는 것만."""
    return tuple(p for p in (PROVIDERS if providers is None else providers)
                 if p.terms.status in (TERMS_CONFIRMED, TERMS_GRAY) and p.key in RUNNERS)


def get(key, providers=None):
    found = next((p for p in visible(providers) if p.key == key), None)
    if found is None:
        raise ProviderError('UNKNOWN_PROVIDER', '목록에 없거나 약관 확인이 끝나지 않은 AI 공급자입니다.')
    return found
