# Blogger MVP 2단계: Windows 로컬 OAuth·블로그 목록

이 문서는 2단계의 인증·읽기 전용 모듈 계약이다. 후속 화면 연결은
[BLOGGER_UI.md](BLOGGER_UI.md)를 참조하며, 이 모듈 자체는 초안을 생성하지 않는다.
실제 Google 로그인, Blogger 조회·초안 생성은 개발 중 실행하지 않았다.
기존 `BloggerDraftClient`, 4A·4B·Streamlit·저장·복구·게시 차단 계약은 변경하지 않는다.

## 방식과 공식 근거 (2026-11-16 확인)

- [Google Desktop OAuth 가이드](https://developers.google.com/identity/protocols/oauth2/native-app):
  Windows PC에서 실행하는 설치형 앱은 시스템 브라우저의 Authorization Code + PKCE와
  loopback 리디렉션을 사용한다. Google Cloud OAuth 클라이언트 유형은 **Desktop app**이다.
  서비스 계정·비밀번호 수집·내장 웹뷰·폐지된 OOB 코드 붙여넣기는 사용하지 않는다.
- [공식 google-auth-oauthlib](https://googleapis.dev/python/google-auth-oauthlib/latest/reference/google_auth_oauthlib.flow.html):
  `InstalledAppFlow.from_client_config()`와 `run_local_server()`를 사용한다.
  라이브러리의 state 검증·PKCE(S256)·listener 종료를 재사용한다.
  `127.0.0.1`만 bind하고 포트는 OS가 선택한다. 콜백 대기는 120초,
  토큰 교환·갱신 HTTP timeout은 30초이다(엄격한 전체 wall-clock 제한은 아님).
  1.5.0의 Windows exclusive binding 코드를 확인했지만 Windows 실제 동작은 미검증이다.
- 권한은 `https://www.googleapis.com/auth/blogger` **하나만 요청**한다.
  목록 읽기만 한다면 `blogger.readonly`로 충분하지만 이후 MVP 초안 생성에는 쓰기 권한이
  필요하므로 이 범위를 선택했다. **Google 권한 자체는 초안 전용이 아니다.**
  profile/email/openid/Drive 등 추가 권한은 요청하지 않는다.
- [Blogs.listByUser](https://developers.google.com/blogger/docs/3.0/reference/blogs/listByUser):
  `GET https://www.googleapis.com/blogger/v3/users/self/blogs?view=AUTHOR&fields=kind,items(id,name,url)`.
  공식 설명상 `items`는 해당 사용자의 Author 또는 Admin 권한이 있는 블로그 목록이다.
  `fetchUserInfo`를 켜거나 별도 계정 프로필을 수집하지 않는다.
- [Blogs 리소스](https://developers.google.com/blogger/docs/3.0/reference/blogs):
  ID·name·URL만 검증·반환한다. 블로그 이름은 HTML을 포함할 수 있으므로 후속 UI에서
  실행하지 않고 안전한 텍스트로 보여야 한다. 목록은 그 시점의 관찰이며 권한 변경·실제
  초안 작성 성공을 보증하지 않는다. 실제 전송 시 401/403 처리는 여전히 필요하다.

## API·수명 계약

`BloggerConnection()` 생성과 모듈 import만으로는 브라우저·listener·외부 요청이 없다.

1. `connect(client_config, allow_network=True)`를 명시적으로 호출한다.
   입력은 호출자가 준비한 `{"installed": ...}` 딕셔너리이며 이 모듈은 파일을 읽지 않는다.
   client ID·secret과 Google 공식 auth/token URI를 검사하고 필요한 필드만 복사한다.
   서버 주소를 사용자 설정으로 바꿔 인증정보를 유출하는 경로는 허용하지 않는다.
   현재 연결이 있으면 먼저 명시적으로 해제해야 한다.
2. 시스템 브라우저로 Google 동의를 받는다. PKCE·state 검증은 공식 라이브러리가 담당한다.
   state 불일치는 토큰 HTTP 전송 전에 차단된다. 취소·대기 만료·기타 실패는 구분된
   고정 문구의 오류이며 연결 성공으로 처리하지 않는다.
3. `list_blogs(allow_network=True)`는 유효한 토큰으로 목록을 한 번 조회한다.
   만료 토큰은 refresh token이 있을 때 공식 `Credentials.refresh()`로 갱신한다.
   갱신 HTTP는 한 번만 허용하고 후속 자동 요청을 차단한다. 401 뒤에 자동 갱신·목록
   재요청을 수행하지 않는다. 갱신 실패·권한 부재 시 다시 연결해야 한다.
4. `select_blog(blog_id, user_selected=True)`는 **현재 성공한 목록**의 ID만 받는다.
   첫 블로그 자동 선택이나 임의 입력 ID는 허용하지 않는다. 선택은 현재 목록의 고유
   catalog ID에 연결된다. 재조회 시작·실패·연결 해제·계정 A→B→A 전환 후 옛 선택은 무효다.
5. `selected_blog(selection)`은 검증된 `Blog(blog_id,name,url)`을 반환한다.
   후속 UI는 이를 원고의 대상과 대조해야 한다. 선택 자체는 초안 전송 승인이 아니다.
6. `access_token_for(selection, allow_network=True)`는 후속 전송 코드가 쓸 짧은 수명의
   토큰을 반환하는 경계이다. 화면·로그·JSON에 출력하지 않고 즉시 사용해야 한다.
   이번 단계에서는 이 함수와 초안 클라이언트를 실제 연결하지 않았다.
7. `disconnect()`는 메모리의 자격증명·목록·선택 연결을 해제한다. 네트워크 요청은 없다.
   Google에서 앱 권한을 철회하는 동작과는 다르다. 완전한 철회는 사용자가
   [Google 계정의 연결 관리](https://myaccount.google.com/connections)에서 수행한다.
   이미 호출자에게 반환된 문자열의 회수나 메모리의 물리적 zeroization은 보장하지 않는다.

## 개인정보·토큰 보호

access/refresh token과 Desktop 클라이언트 설정은 **메모리만 사용**한다.
이름·이메일을 조회하지 않으며 계정 연결 상태는 `connected`로만 확인한다.
`BloggerConnection`은 repr에 자격증명을 표시하지 않고 pickle 직렬화를 거부한다.
작업·복구 JSON, 환경변수, 레지스트리, 별도 token.json에 쓰는 기능은 없다.
자동 저장/복구 시 OAuth 객체를 복사·직렬화하거나 과거 전송 승인을 되살려서는 안 된다.

공식 라이브러리도 DEBUG에서 토큰을, 콜백 로그에서 authorization code를 기록할 수 있다.
인증·갱신의 현재 스레드에서는 관련 라이브러리 logger 출력을 차단하고 작업 후 필터를
원복한다. authorization URL의 콘솔 출력도 끈다. 오류 본문·자격증명·원문은 예외에 넣지 않는다.
HTTP 리디렉션은 인증 세션의 실제 요청 경계와 목록 transport에서 거부한다.
토큰 교환의 `allow_redirects`를 단순히 fetch_token의 추가 인자로 전달하면 form 필드가
되는 라이브러리 특성이 있어, 별도 회귀 테스트로 실제 HTTP kwargs를 확인한다.
외부 디버거의 지역변수 수집·커스텀 transport의 로깅·저수준 HTTP 디버그 출력까지 막는
샌드박스는 아니다. 그런 디버그 설정은 실제 인증에서 사용하지 않아야 한다.

MVP는 영속 토큰 저장이 필요하지 않다. 재시작하면 다시 연결한다.
추후 지속 로그인이 필요하면 Windows Credential Manager 또는 현재 사용자에게 묶인
DPAPI 저장을 별도 설계한다. 단순 AppData 평문 JSON은 권장하지 않는다.
이번 단계는 OS 저장소를 구현하거나 기존 인증 파일을 열지 않는다.

## 조회 검증·오류

HTTP 응답 최대 256KiB, 블로그 최대 100개이다. 넘으면 자동 절단하지 않고 전체 조회 실패다.
지원하지 않는 페이지 토큰도 부분 목록으로 성공 처리하지 않는다.
잘못된 UTF-8·중복 JSON 키·잘못된 ID/이름/URL·중복 ID가 있으면 전부 거부한다.
ID는 기존 초안 모듈과 동일하게 ASCII 숫자 1~32자, 이름은 비어 있지 않은 500자 이하,
URL은 4,096자 이하이며 인증정보·공백·제어문자 없는 HTTP(S)만 허용한다.
URL을 자동으로 열거나 DNS 조회·외부 리소스 수집을 수행하지 않는다.

- `BloggerOAuthCancelled`: 사용자 취소 또는 콜백 대기 만료
- `BloggerOAuthStateError`: 요청 state 불일치
- `BloggerOAuthRefreshError`: 만료·갱신 실패, 연결·기존 선택 무효화
- `BloggerOAuthError`: 기본 거부·설정/권한·기타 연결 실패
- `BloggerBlogsAuthenticationError`: 401, 연결 해제
- `BloggerBlogsPermissionError`: 403, 목록·선택 무효화
- `BloggerBlogsNetworkError`: timeout·네트워크·기타 HTTP 실패, 자동 재시도 없음
- `BloggerBlogsResponseError`: 잘못된 응답·크기 초과, 부분 목록 없음

## PR #15 초안 클라이언트의 재시도 정책

기존 `BloggerDraftClient` 코드는 변경하지 않았다.
401/403 거부(`rejected`)와 타임아웃·5xx·잘못된 성공 응답(`uncertain`)은 구분된다.
이번 단계의 연결 복구나 토큰 갱신은 초안 시도 기록·승인에 영향을 주지 않는다.
**정상적으로 다시 로그인해도 동일 초안 요청의 차단은 자동 해제하지 않는다.**
조회는 사용자가 명시적으로 재시도할 수 있지만, 이는 초안 POST 재시도와 별개다.

후속 UI가 유지할 최소 정보는 연결 객체, 현재 catalog/선택, 동일 세션의 기존 초안
클라이언트, 요청 SHA-256·대상 ID·시도 상태·성공 영수증이다. 토큰 자체를 상태 딕셔너리나
저장 데이터에 따로 복사하지 않는다. 계정 전환 시 전송 승인·대상 선택을 새로 받아야 한다.
로그아웃이나 인증 오류를 이유로 초안 클라이언트를 새로 만들어 차단을 우회하면 안 된다.
재시작·다중 탭의 중복 방지는 여전히 미보장이다. 불확정 결과를 먼저 Blogger에서
확인하는 정책이 필요하며 자동 재전송은 금지한다. 명확한 인증 거부 뒤의 수동 재요청
예외는 후속 UI에서 별도 승인과 안전한 조건을 정하기 전에는 제공하지 않는다.
복잡한 전송 기록 저장 시스템은 이번 단계에서 추가하지 않는다.

## Windows에서 사용자가 직접 준비할 사항

1. Google Cloud에서 프로젝트를 선택하고 Blogger API v3를 활성화한다.
2. Google Auth Platform의 동의 화면·대상 사용자를 설정한다. 테스트 앱이면 사용하는
   Google 계정을 테스트 사용자로 등록한다. 배포 범위에 따른 Google 검증 요건은 별도 확인한다.
3. OAuth client 유형 **Desktop app**으로 생성한다. 로컬 PC에서 시스템 브라우저를 사용한다.
   웹 서버용 client나 서비스 계정으로 대체하지 않는다.
4. 내려받은 client 설정은 **저장소 밖** 사용자 전용 폴더에 두고 ACL을 제한한다.
   모듈에는 신뢰 가능한 로컬 코드가 읽은 설정 딕셔너리만 전달한다. 설정 파일 경로를
   로그에 쓰지 않는다. 흔한 client_secret/token 파일명은 .gitignore에도 추가했다.
5. 기존 가상환경에서 `python -m pip install -r requirements-blogger.txt`를 실행한다.
   공식 인증 라이브러리 및 추가 의존성은 고정 버전이며 기존 앱 의존성도 포함한다.
6. PC의 기본 브라우저·127.0.0.1 리디렉션·방화벽·포트 반환·취소·갱신·권한 철회를
   실제 Windows 환경에서 확인한다. 이번 개발에서는 수행하지 않았다.

다음 단계는 Streamlit의 명시적 연결/해제/조회 버튼, 안전한 블로그 이름 표시와 대상 선택,
연결·선택 변경 시 동의 초기화, 현재 원고 및 실제 전송 미리보기, 기존 승인 계약 연결이다.
그 단계에서도 UI 재실행만으로 로그인·조회·초안 전송을 실행해서는 안 된다.

## 오프라인 검증

Linux / Python 3.12.14, google-auth 2.62.2, google-auth-oauthlib 1.5.0에서
신규 20개 + 기존 관련 118개 = 138개 통과, 실패 0개·건너뜀 0개이다.
실제 OAuth 라이브러리의 state/PKCE 경로도 Fake browser/WSGI/HTTP로만 실행했다.
외부 네트워크는 run_offline.py로 차단했으며 사용자 JSON·원장은 변경하지 않았다.
`pip check` 통과. 의존성은 별도 임시 경로에 설치하여 기존 가상환경을 바꾸지 않았다.
전체 UI 회귀·Windows·실제 Google 계정 권한·블로그 목록은 미검증이다.

## 실행 모드 (-Blogger)

기본 실행기(오프라인·Gemini 무료·Tavily)는 Google 인증·Blogger 호스트를 모두 막는다. 연결하려면 `scripts\Start-AIBlog.ps1 -Blogger`
(또는 `AI블로그-Gemini무료-Blogger초안-실행.cmd`)로 실행한다. 이 모드는 `network_guard.BLOGGER_HOSTS`의 두 호스트만 추가로 연다.

- `oauth2.googleapis.com`: 인증 코드 → 토큰 교환, 토큰 갱신
- `www.googleapis.com`: Blogger API v3(블로그 목록 GET, `posts?isDraft=true` POST)

`accounts.google.com` 로그인 화면은 사용자의 기본 브라우저가 열고, 응답은 127.0.0.1 임시 포트로 받으므로 Python 프로세스에는 열지 않는다.
포트 443과 공개 IP 검사는 그대로 적용되고, 수집 정책은 이 호스트들을 계속 수집 대상에서 거부한다. 오프라인과 함께 쓰면 두 호스트가
해석한 IP 외의 외부 연결은 없다. GOOGLE_*·BLOGGER_* 환경변수는 이 모드에서도 앱에 전달하지 않는다.

