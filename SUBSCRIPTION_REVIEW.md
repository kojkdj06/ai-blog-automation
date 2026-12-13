# 구독 AI 근거 대조 (선택지 C, 2026-12-13)

간편 최종 검수 ② 문장별 대조 위에 "AI 의견 받기" 칸을 추가한다. 구독 중인 AI의 공식 CLI(지금은 Claude Code)로
원고 문장과 등록 원문 구절을 대조해 **제안**을 받고, [일치]·[수정 필요]는 사람이 누른다.

## 켜는 법
- 기본 꺼짐. `AI블로그-Gemini무료-Claude검토-실행.cmd`(또는 `Start-AIBlog.ps1 -ClaudeReview`)로 실행할 때만
  `AIBLOG_SUBSCRIPTION_REVIEW=claude_cli`가 설정되어 칸이 보인다.
- 집 PC에서 `claude auth login`으로 **Claude 구독 계정**에 로그인돼 있어야 한다.

## 한 번 실행되는 순서 (동의 1번 = 실행 1번)
1. "AI에 보낼 문장 준비 (보내지 않음)": 로컬 계산만. 아직 의견이 없는 사실 문장 최대 3개, 문장당 근거 후보 최대 3개.
   공개 HTTPS로 수집했고 원본 추적이 '변경 없음'인 자료만. 연락처·주민번호 형식·키가 섞인 문맥은 뺀다.
2. 받는 곳·문장 수·자료 수·글자 수와 보낼 내용 전체를 보여 준다. 동의 체크 → "동의하고 AI 의견 받기 (1회)".
3. 실행 직전: 내용이 준비 때와 같은지 다시 계산 → 환경변수를 허용 목록만 남김(API 키·토큰·다른 공급자 설정 제거,
   `CLAUDE_CODE_MAX_RETRIES=0`, CLAUDE.md·자동 메모리 끔 `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`·`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`) → `claude auth status --json`이 `authMethod: claude.ai`일 때만 진행 → 원장 1건 예약.
4. 빈 임시 폴더에서 `claude -p --output-format json --json-schema … --system-prompt … --tools "" --strict-mcp-config
   --no-session-persistence --disable-slash-commands --model sonnet` 실행(질문은 표준 입력). `--bare` 금지.
5. `structured_output`만 꺼내 기존 `semantic_review.parse_response`로 검사(인용이 보낸 원문 위치와 정확히 같아야 하고
   하나라도 틀리면 전체 거부). 통과하면 문장별 "AI 의견(제안 · 확정 아님)"으로 표시.

실패(로그인 방식 다름·로그인 만료·사용량 한도·시간 초과 180초·형식 오류·인용 불일치)는 이유만 보여 주고 끝난다.
자동 재시도, 다른 AI·API 키로의 전환은 없다. 사람이 줄별로 판정하면 된다.

## 기록과 경계
- AI 의견은 세션에만 있고 최종 검수 기록(final_review)에 쓰지 않는다. 검수 통과 조건은 바뀌지 않았다.
- 원고·제목·자료가 바뀌면 AI 의견은 지워진다. 동의는 1회용이다.
- 원장: `%LOCALAPPDATA%\AIBlogAutomation\claude-review-v1\usage.sqlite3`(Gemini 원장과 별개). 해시·건수·상태만.
  처음 쓸 때 폴더째 없으면 만들고, 폴더는 있는데 파일만 없으면 만들지 않고 막는다.
  앱 상한 하루 10회·한 달 100회(Gemini 앱 상한과 같은 숫자로 시작, 구독 한도에서 나온 숫자 아님).

## 공급자 구조 (review_providers.py)
공급자마다 실행 명령·로그인 확인·API 키 차단(환경변수 허용 목록·금지 옵션)·약관 확인 상태·결과 꺼내기만 따로 둔다.
목록은 코드에 고정(`PROVIDERS`), 약관 '미확인' 공급자는 화면·실행 모두 불가. 원장 이름은 공급자별.
다른 AI(예: Codex)를 추가하려면 공식 약관·로그인 우선순위를 다시 확인하고 날짜·출처를 적은 뒤 `RUNNERS`에 추가한다.

## 확인 안 된 것 (집 PC에서 확인 필요)
- 실제 claude.exe로 위 인자가 받아들여지는지, Windows에서 JSON 형식 인자 전달, `CLAUDE_CODE_MAX_RETRIES=0`이 재시도 0회로
  동작하는지, `claude`가 .exe가 아니라 .cmd로 설치된 경우(지금은 막음).
- 실제 구독 사용량 소모량(문장 3개 1회당).
