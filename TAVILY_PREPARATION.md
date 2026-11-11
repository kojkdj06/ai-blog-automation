# v0.3-2A Tavily 준비 상태

실제 API 요청은 수행하지 않았습니다. Mock이 기본 모드이며, 실제 요청 활성화·원장 초기화·키 설정은 이번 작업에서 하지 않았습니다.

## v0.3-2B 설정 완료 상태 (2026-11-06)

- 사용자 대시보드 확인: Researcher 무료, 월 1,000, 사용 0, 종량제 비활성. 계정에 대한 API 조회는 하지 않았습니다.
- 실제 운영 원장: `E:\ai-blog-automation\data\private\tavily_budget_2026-11.sqlite3`
- 기간 2026-11 / total=1000 / used=0 / reserved=0 / calls=0 / halted=0.
- 200크레딧 보호, 허용 800크레딧. 테스트 과정에서 운영 원장을 소비하지 않았습니다.
- `configured_ledger_path()`는 환경변수 TAVILY_LEDGER_PATH가 없으면 위 프로젝트 기준 월별 절대 경로를 사용하고 현재 Python 프로세스의 환경변수에 반영합니다. 작업 디렉터리와 무관하며 사용자/시스템 환경변수는 수정하지 않습니다.
- 명시적으로 설정된 경로가 있으면 우선합니다. 상대 경로도 프로젝트 기준으로 해석합니다. 원장은 자동 생성·초기화하지 않습니다. 기간 변경 시 새 원장을 별도 확인해야 합니다.
- TAVILY_API_KEY는 환경변수에서만 읽습니다. 이번 작업에서 키를 출력하거나 파일에 저장하지 않았습니다.
- TAVILY_ENABLE_NETWORK는 미설정/0으로 유지합니다. 최초 실제 검색 직전에 별도 활성화해야 합니다.
- `.gitignore`에서 data/, DB와 SQLite 부속 파일, .env*, secrets.toml, 개인 키, backups/, .venv/를 제외합니다. 현재 프로젝트는 Git 저장소가 아니며, 임시 Git 저장소로 제외 규칙을 검증했습니다. 추후 Git 추적 전에 제외 상태를 재확인하세요.
- 기존 43개 + 설정 테스트 4개 = 47개 통과. 실제 Tavily API 요청 없음.

아래는 v0.3-2A 단계의 설계 및 준비 지침입니다. 당시 '원장 미생성' 상태는 위 설정 완료 내용으로 갱신되었습니다.

## 경계
- TavilyProvider.search(topic, scenario)는 기존 SearchProvider 계약에 맞는 SearchResult 목록을 반환합니다. scenario는 Mock 전용이므로 Tavily에서는 사용하지 않습니다.
- 제목과 URL은 검색 결과입니다. content는 metadata.summary에 검색 요약으로만 기록합니다.
- source_type/published_at은 미확인(null), original_access_status는 not_fetched, evidence는 빈 목록입니다.
- raw_content와 AI answer는 요청하지도, 저장하지도 않습니다. 응답 전체나 인증 헤더를 로그/JSON에 남기지 않습니다.
- Tavily 결과는 common_search_results로 표시·보관하며 Mock sources와 분리합니다. 현재 검증기로 전달하지 않습니다.

## 실제 테스트 전에 필요한 별도 확인
1. 사용자가 무료 요금제와 종량제 비활성 상태, 당월 무료 총량·기존 사용량·다른 실행의 예약량을 확인해야 합니다. 계정 상태는 코드가 확인하지 않습니다.
2. search_budget.CreditLedger.initialize(path, period, free_total, used, reserved)로 별도 SQLite 원장을 준비해야 합니다. period는 한국 시간 기준 YYYY-MM입니다. 기존 원장은 덮어쓰지 않습니다. 실제 원장은 아직 만들지 않았습니다.
3. 모든 프로세스가 같은 계정의 동일 원장을 사용해야 합니다. 다른 도구에서 소비한 크레딧은 자동 동기화되지 않습니다. 정확한 초기 사용량이 필요합니다.
4. 환경변수 TAVILY_API_KEY, TAVILY_LEDGER_PATH를 서버 측에서 준비해야 합니다. 키 값을 소스·로그·작업 JSON에 입력하지 않습니다.
5. TAVILY_ENABLE_NETWORK는 미설정/0이 기본 차단입니다. 별도 승인 전에는 1로 설정하지 않습니다. UI에서도 Tavily를 명시적으로 선택해야 합니다.
6. 요청 1회는 basic 1크레딧으로 예상합니다. auto_parameters/include_raw_content/include_answer는 false, max_results는 5, timeout은 10초입니다. 자동 재시도는 없습니다.

## 예산
- used + reserved + expected <= floor(free_total * 0.8)인 경우에만 예약 후 실행합니다.
- 원장은 SQLite 트랜잭션으로 예약하여 동시 호출의 예산 중복 사용을 막습니다.
- 성공 시 사용량을 정산하고 예약을 해제합니다. usage가 없으면 예상치 1을 보수적으로 사용량에 기록합니다.
- 호출 횟수(call_attempts), 누적 사용량(used_credits), 미확정·실행 중 예약량(reserved_credits)을 stats()로 확인할 수 있습니다. 계정의 청구 내역을 대신하지 않습니다.
- 실패·중단은 과금 여부를 알 수 없으므로 예약을 유지합니다. 재시작해도 예약을 자동 해제하지 않습니다. 월 변경도 자동 초기화하지 않습니다.
- 예상보다 높은 사용량은 보고량을 기록하고 원장을 차단합니다. 관리자 확인이 필요합니다.
- 키를 변경하거나 원장을 지워 사용량을 초기화하면 보호가 무효화될 수 있습니다. 이 보호는 공급자 측 결제 한도가 아닙니다.

## 오류
- disabled / missing_key / BudgetError: 요청 전 차단
- authentication: 401/403
- rate_limit: 429
- budget: 432/433
- timeout / network / http_error / invalid_response: 통신·응답 오류
- unexpected_usage: 예상 초과 크레딧, 후속 호출 차단
- 오류 본문과 원본 예외에는 비밀 값이 있을 수 있어 화면·로그에 출력하지 않습니다.

## 테스트
.\\.venv\\Scripts\\python.exe -B -m unittest discover -s tests -v

이번 최종 실행: 기존 33개 + 신규 10개 = 43개 통과. 사용자 JSON은 변경하지 않았습니다.

## 공식 문서 확인
- https://docs.tavily.com/documentation/api-reference/endpoint/search
- https://docs.tavily.com/documentation/api-credits

실제 자격·무료 잔여량·응답·네트워크 동작은 아직 검증하지 않았습니다. 원문 수집과 AI 사실 검증도 구현하지 않았습니다.
