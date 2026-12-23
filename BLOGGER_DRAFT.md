# Blogger MVP 1단계: 초안 전송 계약

1단계의 독립 전송 모듈이다. 후속 OAuth 및 화면 연결은 [BLOGGER_OAUTH.md](BLOGGER_OAUTH.md),
[BLOGGER_UI.md](BLOGGER_UI.md)를 참조한다. 작업 JSON·자동 저장·복구에 전송 상태를 저장하지 않는다.
기존 `publication_ready=False`, Mock/4A/4B 검토, 사용자 승인 정책은 변경하지 않는다.
사람의 원고 확인은 사실 검증 완료를 뜻하지 않으며 AI 판단은 전송 승인이 아니다.

## 공식 계약 확인 (2026-11-16)

- [Posts: insert](https://developers.google.com/blogger/docs/3.0/reference/posts/insert):
  `POST https://www.googleapis.com/blogger/v3/blogs/{blogId}/posts`, 선택 인자 `isDraft`,
  OAuth 범위 `https://www.googleapis.com/auth/blogger`, Posts 리소스 요청·응답.
  이 구현은 `?isDraft=true`를 항상 지정하며 이를 변경하는 인자를 제공하지 않는다.
- [Posts 리소스](https://developers.google.com/blogger/docs/3.0/reference/posts):
  HTML `content`, 제목 `title`, `id`, `blog.id`, 관리자 수준 응답의 `status`를 확인했다.
- [Google 공식 Python 클라이언트의 v3 discovery 명세](https://github.com/googleapis/google-api-python-client/blob/main/googleapiclient/discovery_cache/documents/blogger.v3.json):
  Post.status의 `LIVE`, `DRAFT`, `SCHEDULED`, `SOFT_TRASHED` 열거값을 확인했다.
  HTTP 200/201이고 kind=`blogger#post`, 유효한 ID, 요청 블로그 ID 일치,
  status=`DRAFT`일 때만 성공한다. 상태가 없거나 다르면 초안 생성 여부 **불확정**이다.
  실제 계정 권한에 따른 상태 필드 제공 여부는 아직 미검증이다.
- [Blogger 인증 안내](https://developers.google.com/blogger/docs/3.0/using#authorizing-requests-and-identifying-your-application),
  [Google OAuth API 호출 안내](https://developers.google.com/identity/protocols/oauth2/web-server#callinganapi):
  호출자가 제공한 OAuth 액세스 토큰을 `Authorization: Bearer` 헤더로만 전달한다.

(2026-12-23 다시 확인) Posts 리소스 설명에서 HTML을 쓸 수 있다고 적힌 것은 `content`뿐이고 `title`은 "The title of
the post."가 전부다. 제목의 `&`·`<`·`>` 표시는 실제 초안에서 확인해야 한다.

로그인·토큰 갱신·블로그 조회·게시글 조회·공개 게시·예약·수정·삭제 기능은 없다.
Google OAuth 범위 자체는 초안 전용 권한이 아니다. 이 모듈의 고정 경로·페이로드가
초안 전송만 허용한다. 호출자 코드와 실행 환경은 신뢰할 수 있어야 한다.
Google 서버가 계약대로 처리하는지 실제 계정으로 검증한 것은 아니다.

## 입력과 순수 함수

`prepare_draft(blog_id, title, body, sources, base_date) -> PreparedDraft`

- 보내는 본문은 편집 원고 그대로가 아니라 **게시용 원고**(`publication.build`, 4단계 "게시용 원고 만들기"와 같은 결과)다.
  핵심 요약·소제목·문단·번호 인용 `[1]`·수치 비교표·작성 기준일·출처 목록이 들어가고 `[자료 ID: …]` 표기는 들어가지 않는다.
  이 모듈이 편집 원고에서 매번 직접 다시 만든다. 호출자가 HTML을 넘길 방법은 없다. (2026-12-23 변경, 이전에는 편집 원고를
  `<br>`로만 바꿔 보냈다.)
- 출처는 등록 자료를 `publication.citation(row)`로 줄인 `{source_id, title, publisher, url}`만 받는다.
  전체 자료 객체·원문·인증 필드를 우연히 전달하면 거부한다. 원고가 인용한 자료만 `PreparedDraft.sources`에 남는다.
- 입력은 변경하지 않고 출처는 복사한다. 같은 입력의 직렬화 결과와 해시는 결정적이다. 오늘 날짜도 스스로 읽지 않고
  `base_date`로 받는다. 파일·환경변수·세션을 읽지 않는다.
- 제목·본문은 비어 있으면 거부한다. 제목 500자, 본문 200,000자, 등록 자료 50개,
  자료 제목 500자·URL 4,096자, 최종 UTF-8 JSON 512KiB 상한.
  직렬화 전 문자 수를 확인하며 HTML escape로 크기가 늘어나면 최종 크기로 다시 거부한다.
  자동 절단은 하지 않는다. 프로젝트의 일반 원고보다 여유 있는 MVP 제한이다.
- 블로그·게시글 ID는 앱 정책상 ASCII 숫자 1~32자만 지원한다.
  Google의 `string` 스키마 전체를 지원한다고 주장하지 않는다. URL·경로·쿼리 주입은 거부한다.
- 사용자 HTML/Markdown은 실행하지 않고 일반 텍스트로 취급한다(`## ` 소제목 줄만 예외). 제목·본문·출처 글자를 모두
  escape하고, 태그는 앱이 직접 쓴 p·br·h2·ul·li·a·table·div·b와 고정 style만 나온다. 출처는 인증 정보 없는 HTTP(S)만
  링크로 만들고 href를 escape한다. 주소가 없는 자료는 글자로만 적는다. 자동 이미지·스크립트·외부 리소스 요청은 없다.
  제목의 특수 문자와 Blogger에서 보이는 모양은 이후 실제 초안에서 확인이 필요하다.
- `revision`: 같은 글인지 가리는 값. 블로그·제목·게시용 원고(작성 기준일 줄만 고정)·렌더러 버전의 정규 JSON SHA-256.
  날짜만 바뀐 같은 글은 `revision`이 같다. 원장과 세션의 중복 차단은 이 값을 쓴다.
  `request_sha256`: 고정 전송 URL과 실제 요청 바이트의 SHA-256. 승인은 `revision`과 이 값에 함께 묶인다.
  `request_bytes`: `title`, `content`만 포함한다. 발행·예약 필드는 생성하지 않는다.

이는 불신 HTML을 허용하는 sanitizer가 아니라 일반 텍스트 변환기이다.
출처 링크의 진위·외부 사이트 안전성을 검증하지 않으며 출처 URL을 수집하지 않는다.
URL 쿼리나 원고에 개인정보가 있으면 그 내용도 Google로 전달되므로 UI에서 전체 내용을
보여주고 사람이 제외하도록 해야 한다. 본문에서 비밀정보를 자동 탐지한다고 보장하지 않는다.

## 승인과 실행

```python
from blogger_draft import prepare_draft, approve_draft, BloggerDraftClient
import publication

draft = prepare_draft(blog_id, title, body, [publication.citation(row) for row in manual_sources],
                      publication.today())
# UI가 현재 원고·대상·실제 전송 내용을 보여주고 사람의 두 확인을 받아야 한다.
approval = approve_draft(
    draft, human_confirmed=True, reviewed_revision=draft.revision,
    approve_transfer=True,
)
# 같은 실행 세션에서 이 인스턴스를 유지한다. 매 클릭마다 새로 만들지 않는다.
client = BloggerDraftClient()
# 실제 네트워크 사용 예시이다. 이번 개발·테스트에서는 실행하지 않았다.
receipt = client.create_draft(
    draft, approval=approval, allow_network=True, access_token=access_token,
)
```

승인·허용값은 기본 거부이며 bool `True`만 인정한다. 제목·본문·블로그·인용한 자료·작성 기준일이 바뀌면
`prepare_draft()`를 다시 호출하고 사람 확인·전송 승인을 다시 받아야 한다.
`create_draft()`는 입력에서 실제 요청을 재구성하여 승인 해시와 전송 바이트를 대조한다.
변조된 PreparedDraft도 거부한다. 호출자는 오래된 편집 상태가 아닌 **현재 입력**을
전달할 책임이 있다. 이 독립 모듈이 Streamlit의 실제 현재 원고를 읽어 확인할 수는 없다.

`DraftApproval`은 신뢰 가능한 UI가 얻은 확인을 주입하는 메모리 계약이다.
사용자 신원을 입증하는 서명·인증 토큰이 아니다. AI 응답·과거 승인·복구 데이터에서
이를 만들지 않아야 하며 작업 JSON이나 복구본에 저장·자동 복원하지 않는다.
`publication_ready`, AI 결과와 이 승인은 연결되지 않는다.

## 전송·오류·중복 방지

`DraftTransport.post(blog_id, body, access_token) -> HTTPResponse`를 Fake로 교체할 수 있다.
기본 `GoogleDraftTransport`는 고정 HTTPS 호스트·POST·`isDraft=true`만 사용하고
리디렉션을 거부한다. 재시도는 없고 read 크기는 256KiB+1, 연결/읽기 timeout은 30초이다.
30초는 엄격한 전체 실행 시간 제한이 아니다. JSON 중복 키·잘못된 UTF-8·잘못된 구조·
초과 응답은 거부한다. 저수준 transport는 승인 확인을 마친 클라이언트의 내부 경계이며
UI가 직접 호출해서는 안 된다.

`BloggerDraftClient`는 Lock 안에서 **전송 전에** 글의 `revision`을 원장에 기록한다. 원장 열 이름은 `request_sha256`
그대로이며(스키마 고정) 날짜가 바뀌어도 같은 글이면 같은 값이다. 2026-12-23 이전 기록은 당시 요청 바이트의 해시라서
새 형식의 글과 겹치지 않는다.
같은 글의 동시 클릭, 성공 후 반복, HTTP 오류·타임아웃·실행 중단 후 반복, 다음 날 다시 보내기를 모두 차단한다.
256개 시도에 도달하면 추가 요청을 거부하며 기존 차단 기록을 자동 삭제하지 않는다.
`attempt_state(draft)`는 not_attempted / in_flight / succeeded / rejected / uncertain만 반환한다.

| 오류 | 의미 및 호출자 조치 |
|---|---|
| `BloggerDraftError` | 입력·크기·변조 오류, 전송 전 거부 |
| `BloggerApprovalError` | 동의 부재·변경된 버전, 전송 0회 |
| `BloggerDuplicateError` | 이미 시도한 내용, 추가 전송 0회 |
| `BloggerAuthenticationError` | 로컬 토큰 형식 오류 또는 HTTP 401 |
| `BloggerPermissionError` | HTTP 403, 권한·API 제한 확인 |
| `BloggerRequestError` | 기타 명확한 4xx 거부(예: 400/429), 자동 재시도 없음 |
| `BloggerTimeoutError` | `BloggerUncertainError` 하위: 생성됐을 수 있음 |
| `BloggerResponseError` | `BloggerUncertainError` 하위: ID·대상·DRAFT 상태 검증 실패 |
| `BloggerUncertainError` | 네트워크·5xx·408/409·리디렉션 등, 결과를 확인하기 전 재전송 금지 |

실행 제어 `BaseException`은 삼키지 않는다. in_flight 기록을 남겨 다음 실행도 차단한다.
실패한 시도도 초기화·재시도하는 API는 없다. 성공 응답은 최소 `DraftReceipt`
(`post_id`, `blog_id`, `status`, `revision`, `request_sha256`)만 반환하며 서버 본문·작성자·URL은 버린다.

중복 방지는 인스턴스 메모리와 이 PC의 공유 원장(`blogger_attempt_store.py`)으로 한다. 원장을 읽거나 쓸 수 없으면
보내지 않는다. 같은 사용자·같은 원장 경로에서는 새 프로세스·새 세션·다중 탭도 함께 차단되지만, 다른 PC에서 같은 글을
보내는 것까지는 막지 못한다. 결과가 불확정이면 먼저 Blogger에서 생성 여부를 확인해야 한다.

토큰은 함수 인자로만 받고 헤더에 넣는다. 코드·로그·작업 JSON·승인·영수증·클라이언트
시도 상태에 보관하지 않는다. 예외에는 고정 문구만 사용하고 서버 오류 본문을 읽지 않는다.
신뢰하지 않는 Fake/커스텀 transport, 디버거의 지역변수 수집, 외부 로깅 미들웨어까지
차단하는 보안 샌드박스는 아니다. OAuth 후속 단계에서도 토큰 저장·로그 정책을 별도로 지켜야 한다.

## 검증 및 다음 단계

가상 원고·Fake HTTP만 사용하며 `tests/run_offline.py`가 외부 네트워크를 차단한다.
UI·실제 Google OAuth·실제 Blogger 초안 생성·Windows 환경은 미검증이다.
이번 기능은 기존 앱에서 아직 호출되지 않으므로 자동으로 외부 전송되는 경로는 없다.

Linux / Python 3.12.14에서 신규 20개 및 기존 관련 98개, 총 118개 통과,
실패 0개·건너뜀 0개를 확인했다. 기존 관련 범위는 OpenAI 생성 단위 테스트 10개,
AI 의미 대조 13개, 4A 25개, 생성 입력 단위 테스트 3개, RecoveryStore 47개이다.
전체·UI 테스트는 실행하지 않았으며 기존 AppTest 시간초과 문제를 재조사하지 않았다.

후속 순서: OAuth 라이브러리/권한·안전한 토큰 수명 → 대상 블로그 확인 → 현재 원고와
출처 전체 미리보기 → 사람 확인 및 별도 초안 전송 승인 → 클라이언트 세션 유지·불확정
결과 보호 → 사용자 별도 승인 후 테스트 블로그에서 초안 1건 및 관리자 화면 확인.
공개 게시·예약은 MVP 범위에서 계속 제외한다.
