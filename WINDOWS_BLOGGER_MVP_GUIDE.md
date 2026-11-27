# Windows 11 Blogger MVP 첫 실행 가이드 — 초안

- 기준 저장소: `kojkdj06/ai-blog-automation`
- 대상: Draft PR #15 / `feature/mvp-blogger-draft-client`
- 고정 커밋: `b37510c160ba77a3c80f38e0844284de97948603`

이 문서는 사용자 본인이 개인 PC에서 나중에 수행할 절차다. 문서 작성 과정에서는
패키지 설치, 인증정보 생성·열람, Google 로그인, Blogger API 호출을 수행하지 않았다.
아래 Windows 명령, Google Cloud 설정 화면, 실제 인증·초안 생성은 모두 **미검증**이다.
실제 연결·조회·초안 전송은 사용자가 각 단계에서 내용을 확인하고 실행한다.

## 1. 확인된 코드와 검증 범위

- 실행 파일은 저장소 루트의 `app.py`이며 데이터 경로는 같은 폴더의 `data/`다.
  기존 작업 폴더 대신 **새 테스트 폴더**를 사용한다. 기존 원고·복구본을 옮기지 않는다.
- 루트 `README.md`는 이 커밋에 없다. 관련 문서는
  [BLOGGER_OAUTH.md](BLOGGER_OAUTH.md), [BLOGGER_UI.md](BLOGGER_UI.md),
  [BLOGGER_DRAFT.md](BLOGGER_DRAFT.md)다. 이 문서들의 이전 단계별 테스트 수와
  화면 번호 설명은 작성 당시 기록이므로 최신 검증 결과와 구분한다.
- `requirements-blogger.txt`는 `-r requirements-migration.txt`를 포함한다.
  기본 앱 패키지와 Blogger 인증 패키지를 한 번에 설치한다.
- 고정 버전: Streamlit 1.66.1, google-auth 2.62.2, google-auth-oauthlib 1.5.0.
  설치된 동일 버전의 메타데이터에서 NumPy 2.5.4는 Python >=3.12,
  Streamlit·pandas는 >=3.11임을 확인했다. 본 가이드는 **64비트 Python 3.12**를 기준으로 한다.
  Python 3.11은 이 고정 의존성 조합에 맞지 않는다.
- 개발 검증 환경은 Linux / Python 3.12.14 / Streamlit 1.66.1이다.
  Python 3.12.14 Windows 설치 파일의 제공 여부나 Windows 패키지 설치는 **미검증**이다.
  공식 배포처에서 설치 가능한 3.12.x를 사용하고 실제 패치 버전을 기록한다.
  다른 Python 계열로 자동 대체하거나 의존성 버전을 임의로 풀지 않는다.
- 최신 전체 오프라인 결과: **602건 중 601 통과, 일반 실패 0, AppTest 3초 시간초과 1,
  건너뜀 0**. 해당 테스트 단독 3회는 모두 통과했으나 원인은 미확정이다.
  전체 테스트가 모두 통과한 상태가 아니다. Fake Blogger 브라우저 흐름은 확인했다.
- 이 Blogger 기능의 실제 Windows OAuth·블로그 조회·서버 응답·HTML 렌더링은 **미검증**이다.
  과거 다른 기능의 Windows 검증으로 이를 대신하지 않는다.

## 2. PC 준비 및 새 저장소 내려받기 — Windows 실행 미검증

Python과 Git이 없으면 공식 배포처에서 설치한다.
[Python Windows](https://www.python.org/downloads/windows/),
[Git for Windows](https://git-scm.com/download/win).
PowerShell을 일반 사용자 권한으로 열고 다음을 확인한다.

```powershell
git --version
py -0p
py -3.12 --version
py -3.12 -c "import struct; print(struct.calcsize('P') * 8)"
```

마지막 출력은 `64`여야 한다. `py` 또는 3.12가 없으면 설치를 확인한 후 중단 지점부터
진행한다. 기존 앱의 Python이나 가상환경을 덮어쓰지 않는다.

```powershell
$parent = Join-Path $env:USERPROFILE 'Projects'
$repo = Join-Path $parent 'ai-blog-blogger-mvp-b37510c'
if (Test-Path -LiteralPath $repo) { throw '이미 있는 폴더입니다. 삭제하지 말고 새 테스트 폴더 이름을 사용하세요.' }
New-Item -ItemType Directory -Path $parent -Force | Out-Null
git clone --branch feature/mvp-blogger-draft-client --single-branch https://github.com/kojkdj06/ai-blog-automation.git "$repo"
if ($LASTEXITCODE -ne 0) { throw 'Clone 실패. 다음 단계로 진행하지 마세요.' }
Set-Location -LiteralPath $repo
git branch --show-current
git rev-parse HEAD
git status --short
```

브랜치는 `feature/mvp-blogger-draft-client`, HEAD는 위 고정 커밋이어야 하며
작업 트리는 깨끗해야 한다. 다르면 **중단**하고 실제 SHA와 차이를 확인한다.
`git reset --hard`, 기존 폴더 삭제, 다른 작업 폴더에서의 브랜치 전환으로 맞추지 않는다.
비공개 저장소 접근이 필요하면 본인 GitHub의 정상 인증을 사용하되 URL에 토큰을 넣지 않는다.

## 3. 가상환경·의존성·앱 실행 — Windows 실행 미검증

이하 명령은 항상 위 저장소 루트에서 실행한다.

```powershell
py -3.12 -m venv .venv
if ($LASTEXITCODE -ne 0) { throw '가상환경 생성 실패' }
.\.venv\Scripts\Activate.ps1
```

PowerShell 정책으로 활성화가 차단돼도 전역 실행 정책을 바꾸지 않는다.
활성화는 편의 기능이며, 아래처럼 가상환경 Python의 전체 상대 경로를 쓰면 필요 없다.

```powershell
.\.venv\Scripts\python.exe -m pip install -r .\requirements-blogger.txt
if ($LASTEXITCODE -ne 0) { throw '고정 패키지 설치 실패. 앱을 실행하지 말고 오류를 확인하세요.' }
.\.venv\Scripts\python.exe -m pip check
if ($LASTEXITCODE -ne 0) { throw '의존성 충돌. 앱 실행을 중단하세요.' }
.\.venv\Scripts\python.exe -c "import sys, streamlit, pandas, requests, google.auth, google_auth_oauthlib; print(sys.version); print('패키지 import 정상')"
.\.venv\Scripts\python.exe -m streamlit version
```

`requirements-blogger.txt`가 기본 파일을 포함하므로 별도의 기본 패키지 설치 명령은 필요 없다.
설치 시 패키지 저장소에 접속하며, 위 명령은 Google 로그인이나 Blogger 전송을 하지 않는다.
고정 버전 설치가 실패하면 버전 변경·무작정 업그레이드 대신 오류와 Python 버전을 기록한다.

```powershell
.\.venv\Scripts\python.exe -m streamlit run .\app.py --server.address 127.0.0.1 --server.port 8501 --server.headless true --browser.gatherUsageStats false
```

명령 창은 켜 둔 채 브라우저에서 `http://127.0.0.1:8501`을 연다.
종료는 해당 PowerShell에서 `Ctrl+C`다. `0.0.0.0` 바인딩, 공개 터널, 외부 배포는 하지 않는다.
Streamlit의 8501 포트와 OAuth의 임시 loopback 포트는 서로 다르다.

## 4. 실제 인증 전에 Mock 기능 확인 — Windows 동작 미검증

1. 화면 제목이 `1.`~`5.`로 표시되는지 확인한다.
2. `1. 작업 입력 및 저장·불러오기`에 가상 주제·참고 메모만 입력한다.
3. `2. 자료 검색 및 원문 수집`의 검색 공급자를 `Mock (기본)`으로 두고
   `Mock 검색 실행`을 누른다. Tavily·실제 URL 수집은 사용하지 않는다.
4. `3. 원고 작성 및 편집`에서 생성 방식을 `Mock (기본)`으로 두고
   `예시 원고 생성`을 누른다. 실제 OpenAI 생성·의미 대조를 실행하지 않는다.
5. 원고를 직접 편집하고 `새 작업 저장` → 저장 파일 선택 → `불러오기`를 확인한다.
   기존 파일 덮어쓰기 대신 새 테스트 폴더의 가상 작업만 사용한다.
   자동 저장도 이 테스트 폴더의 `data/private/recovery/`에 생성될 수 있다.
6. `4. 검증·승인 및 게시 준비 상태`에서 `원고 재검증`을 확인한다.
   Mock 검토는 사실 검증이 아니며 게시 가능 여부는 불가를 유지해야 한다.
7. `5. Blogger 비공개 초안 임시저장`에서 미연결 상태, 권한 안내, 대상 미선택 상태를 확인한다.
   대상이 없으면 전송 버튼이 없거나 사용할 수 없어야 한다.

초기 실행·입력 변경·rerun만으로 Google 로그인·목록 조회·초안 전송이 발생하면 중단한다.
OAuth 및 Blogger 검증용 원고는 예시 정책 원고 그대로가 아니라 아래 가상 내용으로 교체한다.

## 5. Google Cloud와 테스트 블로그 준비 — 실제 설정·화면 미검증

다음은 사용자가 Google 공식 콘솔에서 직접 수행한다. 이 가이드는 자격증명을 포함하지 않는다.
메뉴 이름·정책·승인 요건은 변경될 수 있으므로 공식 화면을 우선한다.

1. [Google Cloud Console](https://console.cloud.google.com/)에서 테스트용 프로젝트를 생성·선택한다.
2. API 라이브러리에서 **Blogger API v3**를 찾아 해당 프로젝트에서 활성화한다.
3. Google Auth Platform / OAuth 동의 화면에서 앱 이름·지원 연락처 등 필수 항목을 설정한다.
   개인 Google 계정이라면 External 대상의 Testing 설정을 검토하고, 사용할 계정을
   테스트 사용자로 등록한다. 조직 계정의 관리자 제한이 있으면 임의로 우회하지 않는다.
4. 데이터 접근 범위 설정을 요구하면 `https://www.googleapis.com/auth/blogger`를 확인한다.
   앱이 요청하는 범위는 이것 하나다. **Google 권한 자체는 초안 전용이 아니며 쓰기 권한을 포함한다.**
   Drive·Gmail·프로필 등 이 앱과 무관한 추가 권한을 부여하지 않는다.
5. OAuth 클라이언트를 **Desktop app(데스크톱 앱)** 유형으로 생성하고 JSON 설정을 내려받는다.
   Web application, 서비스 계정, API 키로 대체하지 않는다.
   웹 앱용 고정 8501 redirect URI를 임의로 등록하는 방식이 아니다.
6. 브라우저의 Blogger 관리자에서 본인 계정에 작성자/관리자 권한이 있는 별도 테스트 블로그를
   준비한다. 실제 운영 블로그와 혼동하지 않도록 이름·주소를 구분한다.
   공개 접근도 제한하려면 Blogger 자체의 독자/개인정보 설정을 별도로 확인한다.
   이번 앱 검증에서는 **글을 공개 게시하지 않는다**.

Testing 상태의 권한 수명, Google 검증·조직 정책, API 할당량/비용 조건은 **미검증**이다.
검증 필요·접근 차단 화면이 나오면 보안 설정을 해제하거나 무관한 권한을 추가하지 말고
공식 안내와 프로젝트·계정·테스트 사용자 설정을 확인한다.

공식 근거:

- [설치형 OAuth / loopback](https://developers.google.com/identity/protocols/oauth2/native-app)
- [Blogger 인증](https://developers.google.com/blogger/docs/3.0/using#authorizing-requests-and-identifying-your-application)
- [작성 가능한 블로그 목록](https://developers.google.com/blogger/docs/3.0/reference/blogs/listByUser)
- [초안 insert와 isDraft](https://developers.google.com/blogger/docs/3.0/reference/posts/insert)

문서 작성 시 위 페이지를 새로 조회하지 않았으며, 저장소 문서·구현의 기존 공식 근거를 인용했다.

## 6. OAuth JSON 보관 — 실제 Windows ACL·읽기 미검증

예시 보관 폴더는 저장소 밖의 `%LOCALAPPDATA%\AI-Blogger-MVP\OAuth`다.
OneDrive·공유 폴더·Git 저장소·`data/`·복구 폴더에는 두지 않는다.

```powershell
$oauthDir = Join-Path $env:LOCALAPPDATA 'AI-Blogger-MVP\OAuth'
New-Item -ItemType Directory -Path $oauthDir -Force | Out-Null
```

탐색기로 내려받은 JSON을 이 폴더에 보관한다. 아래 이름은 **예시**일 뿐이며 실제 파일명을 사용한다.
`C:\Users\<본인 사용자명>\AppData\Local\AI-Blogger-MVP\OAuth\desktop-client.json`

- 파일 속성 → 보안에서 다른 일반 사용자나 Everyone에 공유되지 않는지 확인한다.
  Windows ACL 설정 방법과 조직 PC 정책은 **미검증**이므로 무차별 권한 변경 명령을 사용하지 않는다.
- 일반 로컬 파일을 사용한다. 앱은 저장소 내부 파일·심볼릭 링크·파일 reparse point·64KiB 초과
  설정 등을 거부한다. 모든 악성 로컬 경로 바꿔치기를 방어하는 것은 아니다.
- 앱에는 **절대 경로만** 입력한다. 따옴표를 덧붙이거나 JSON 내용·client secret·토큰을 붙여넣지 않는다.
- JSON 내용, OAuth 주소의 code/state, 인증 화면 전체를 로그·스크린샷·채팅·GitHub에 올리지 않는다.
  인증정보가 노출됐다면 검증을 멈추고 Google의 공식 철회·재발급 절차를 따른다.
- 앱은 액세스/갱신 토큰을 메모리에만 두며 `token.json` 등을 생성하지 않는다.
  세션 종료 후 다시 연결해야 한다. `.gitignore`는 보조 수단이며 비밀파일 외부 보관을 대신하지 않는다.

## 7. 실제 Google 연결 → 목록 조회 — 모두 미검증

1. Mock 검증이 끝난 새 테스트 세션 하나만 사용한다. 다른 탭·PC에서 같은 초안을 전송하지 않는다.
2. `5.` 영역의 `저장소 밖 Desktop OAuth JSON 파일의 절대 경로`에 위 경로를 입력한다.
3. `OAuth 설정 불러오기`를 누르고 `메모리에 준비됨 (내용 비표시)`를 확인한다.
   입력만으로 파일을 읽거나 로그인하지 않는다.
4. 계정 연결 및 Blogger 권한 요청 허용을 체크한 뒤 `Google 계정 연결`을 한 번 누른다.
5. 시스템 브라우저에서 프로젝트의 앱과 본인 테스트 계정·Blogger 권한 범위를 확인한다.
   권한이 초안 전용이 아님을 이해한 경우에만 사용자가 직접 동의한다.
6. 앱은 `127.0.0.1`의 OS 선택 임시 포트로 OAuth 콜백을 기다린다.
   앱·인증 브라우저를 같은 Windows PC에서 실행한다. 원격 서버·클라우드 주소로 대체하지 않는다.
   브라우저에서 응답을 받았다는 표시만으로 성공을 단정하지 말고 앱의 `연결됨`을 확인한다.
7. 목록 조회 허용을 별도로 체크하고 `Blogger 블로그 목록 조회`를 한 번 누른다.
8. 목록에서 테스트 블로그를 **직접 선택**하고 이름·ID·URL이 Blogger 관리자 화면과 맞는지 확인한다.
   목록이 없으면 작성 권한·로그인 계정을 확인한다. 임의 ID를 코드에 넣어 우회하지 않는다.

연결·조회 버튼은 각각 외부 요청을 허용하는 별도 단계다. 이 단계는 초안 전송 승인이 아니다.
코드상 콜백 대기는 120초, 토큰 교환·갱신 및 HTTP timeout은 30초이나
엄격한 전체 실행 시간 제한은 아니다. 로컬 방화벽·기본 브라우저·loopback 실제 동작은 미검증이다.

## 8. 가상 원고 초안 1건 전송 → 관리자 검증 — 모두 미검증

전송 전 `3.` 영역의 제목·본문을 다음과 같이 직접 교체한다.

```text
제목: Blogger MVP 비공개 초안 테스트
본문:
이 글은 기능 검증용 가상 원고입니다.
실제 정책·지원금·사실 안내가 아닙니다.
공개하지 않습니다.
```

출처 첨부도 확인하려면 `2.`의 사용자 원문 등록에 개인정보 없는 가상 자료를 직접 등록한다.
예: 제목 `가상 출처 링크 테스트`, 발행기관 `가상 기관`, 원문 `출처 첨부 기능 검증용입니다.`,
URL `https://example.invalid/mvp-test`. 존재하지 않는 테스트용 주소이며 검증된 근거가 아니다.
URL 수집 버튼은 누르지 않는다. `5.`의 첨부 출처 목록에서 이 자료를 명시적으로 선택한다.
Mock 검색 요약은 이 등록 출처를 대신하지 않으며 URL 없는 자료는 첨부되지 않는다.

1. 최종 미리보기에서 대상 이름·ID·URL, 제목, 본문 전체, 선택 출처 제목·URL을 확인한다.
2. `실제 전송 JSON 전체 (인증 정보 제외)`를 펼쳐 제목·본문·출처 외 개인정보가 없는지 확인한다.
   API 키·인증 헤더는 표시되지 않아야 한다. 요청 SHA-256과 전송 크기도 확인한다.
3. 본문은 일반 텍스트를 escape한 HTML로 변환된다. Markdown 서식 렌더링은 보장하지 않는다.
   한글·줄바꿈·출처 링크가 실제 Blogger에서 어떻게 보이는지는 아직 미검증이다.
4. 사람 확인 체크와 별도의 초안 전송 동의 체크를 모두 한다.
   기존 `4.` 승인이나 AI 결과로 이 두 동의를 대체하지 않는다.
5. 전송 전 안전 점검으로 제목 또는 첨부 출처를 바꿔 두 체크가 해제되는지 확인한다.
   최종 내용으로 되돌린 다음 다시 확인·동의한다. 이 단계에서는 전송 버튼을 누르지 않는다.
6. `Blogger 비공개 초안 1건 임시저장`을 **한 번만** 누른다. 기다리는 동안 다시 누르거나
   새로고침·앱 재시작·탭 복제를 하지 않는다.
7. 앱의 초안 ID·대상 ID·`DRAFT` 상태를 확인한다. `isDraft=true`는 전송 코드에 고정돼 있다.
   앱의 성공 메시지만으로 서버 상태 검증을 끝내지 않는다.
8. Blogger 관리자에서 해당 테스트 블로그의 글 목록을 열고 새 글이 **초안**인지 확인한다.
   제목으로 검색하고, 가능한 경우 편집 URL의 post ID와 앱의 초안 ID도 비교한다.
9. 생성 수가 1건인지, 제목·본문·줄바꿈·출처 링크가 맞는지 확인한다.
   **게시/공개/예약 버튼은 누르지 않는다.** 확인을 위해 본문이나 서버 글을 추가 수정하지 않는다.
10. 비밀정보 없는 검증 기록에 날짜·환경 버전·성공/실패·대상/초안 ID·상태를 필요한 범위에서 남긴다.
    기존 원고 내용이나 요청/응답 전문은 공유하지 않는다. 한 번 생성됐으면 이번 전송 검증은 종료한다.

`publication_ready=False`는 공개 게시 보호 정책이다. Blogger의 비공개 초안 전송은
별도 사람 확인·승인으로 실행되며, AI·Mock 판단을 사실 검증 완료로 바꾸지 않는다.

## 9. 오류가 나면 중단·확인하는 방법

다음은 코드의 보호 정책에 따른 대응이다. 실제 서비스에서의 오류별 동작은 **미검증**이다.

| 상황 | 조치 |
|---|---|
| 설정 불러오기 실패 | 연결·전송하지 말고 Desktop 유형, 저장소 밖 일반 파일, 크기·권한을 확인한다. 내용은 공유하지 않는다. |
| 인증 취소·권한 거부·대기 만료 | 앱 연결 상태를 확인한다. 연결 재시도는 설정과 의사를 다시 확인한 뒤 명시적으로 수행한다. 초안은 자동 전송되지 않는다. |
| OAuth state 불일치 | 연결을 중단한다. 오래된 인증 탭을 재사용하지 말고 앱·계정·로컬 콜백을 확인한다. URL의 code/state를 복사해 공유하지 않는다. |
| 목록 조회 실패·401/403·빈 목록 | 계정·테스트 사용자·Blogger 작성 권한·API 활성화·정책을 확인한다. 명시적 재연결/재조회와 초안 POST 재시도는 별개다. |
| 전송 내용 변경 안내 | 현재 미리보기를 다시 읽고 두 체크를 새로 한다. 안내를 없애기 위해 차단 코드를 바꾸지 않는다. |
| 일반 보호 오류 | 모든 오류를 내용 변경으로 단정하지 않는다. 연결·대상·선택·승인 상태를 확인한다. 실제 전송 시도가 있었는지 불명확하면 관리자에서 먼저 확인한다. |
| 초안 거부·인증 오류 | 같은 요청의 재전송은 현재 세션에서 차단된다. 다시 로그인해도 차단이 해제되지 않는다. 새 클라이언트·새 세션으로 우회하지 말고 결과와 원인을 확인한 뒤 별도 재시험 여부를 결정한다. |
| 초안 timeout·네트워크 오류·잘못된 성공 응답·앱 중단 | **생성됐을 수 있다.** 즉시 재전송을 중단하고 Blogger 관리자에서 제목·ID·생성 수·초안 상태를 확인한다. 현재 세션의 추가 전송이 차단될 수 있다. |
| 앱은 불확정, Blogger에는 초안 존재 | 재전송하지 않는다. 서버의 초안 상태·내용을 확인하고 응답 호환성 조사 대상으로 기록한다. |
| 앱은 불확정, 관리자에서도 확인 불가 | 실패로 단정하거나 재시작해 보내지 않는다. 결과 미확정으로 남기고 추가 승인·조사 전 전송을 중단한다. |

앱의 `Google 연결 해제`는 메모리 연결만 해제한다. Google의 권한 철회와 다르다.
검증 후 필요하면 사용자가 [Google 계정 연결 관리](https://myaccount.google.com/connections)에서
앱 권한을 철회한다. 앱/브라우저 세션을 재시작하거나 다중 탭을 쓰면 전송 시도 기록이
사라질 수 있어 완전한 중복 방지를 보장하지 않는다. **결과 확인 전 재시작·재전송은 금지한다.**

## 10. Windows 문제 확인 명령 — 실제 실행 미검증

모두 저장소 루트의 일반 PowerShell에서 실행한다. 인증 파일·환경변수 전체·토큰은 출력하지 않는다.

```powershell
git rev-parse HEAD
git status --short
.\.venv\Scripts\python.exe --version
.\.venv\Scripts\python.exe -c "import sys; print(sys.executable)"
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pip show streamlit google-auth google-auth-oauthlib
Test-NetConnection -ComputerName 127.0.0.1 -Port 8501
Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue
```

- **Python/import 오류:** 다른 Python으로 실행했는지 확인한다. 위 가상환경 경로를 사용한다.
  Windows wheel 부재·버전 충돌은 미검증이다. 설치 실패 상태로 계속 실행하지 않는다.
- **활성화 스크립트 차단:** 정책 완화 없이 `.venv\Scripts\python.exe`를 직접 쓴다.
- **8501 사용 중:** 다른 앱을 임의로 종료하지 않는다. 필요하면 이 테스트 앱만
  `--server.port 8502`로 실행하고 브라우저 주소도 8502로 바꾼다. OAuth 임시 포트는 별도다.
- **브라우저 연결 실패:** Streamlit 프로세스·로컬 주소·포트를 확인한다. 공개 터널을 만들지 않는다.
- **OAuth 브라우저/콜백 실패:** 기본 브라우저와 같은 PC의 loopback 접근, 시간 설정,
  VPN·보안 소프트웨어·조직 정책을 확인한다. 방화벽/인증서 검증을 전역 해제하지 않는다.
- **토큰 만료·갱신 실패:** 연결·목록을 다시 확인하되 초안 시도 차단은 유지한다.
  토큰 파일을 새로 만들거나 자격증명을 작업 JSON에 넣지 않는다.
- **화면 번호:** 기준 커밋에서는 특수문자 대신 `1.`~`5.`다. 다르면 HEAD를 확인한다.
- **이상한 서버 상태:** 앱의 성공/불확정 표시와 Blogger 관리자 결과를 따로 기록한다.
  오류 로그를 공유할 때 로컬 사용자 경로·이메일·원고·인증 관련 URL과 값을 제거한다.

선택적으로 실제 연결 전에 오프라인 검사를 실행할 수 있다. 가상 데이터/Fake API만 사용하며
기존 AppTest 3초 제한을 바꾸지 않는다. 아래 명령의 Windows 실행 결과도 **미검증**이다.

```powershell
.\.venv\Scripts\python.exe -B .\tests\run_offline.py test_blogger_draft test_blogger_oauth test_blogger_ui
```

이 가이드는 새 문서 초안이다. 실제 Windows 실행 결과·Google 권한·초안 상태·원인 미확정인
간헐적 AppTest 시간초과를 해결됐다고 주장하지 않는다. 실제 검증 후에도 비밀정보 없이
확인된 범위와 미검증 범위를 구분해 기록해야 한다.
