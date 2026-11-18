# Blogger MVP Windows 실사용 검증 결과

- 검증일: 2026년 11월 17일
- 환경: 개인 Windows 11 PC, Python 3.12.10 가상환경
- 저장소: `kojkdj06/ai-blog-automation`
- 브랜치: `feature/mvp-blogger-draft-client` (Draft PR #15)
- 검증 기준: `136ccb88c99cfd81faa213c93e2c43cc67569849`
- 근거: 사용자가 직접 수행하고 보고한 실사용 결과

실행 절차는 [Windows 가이드](WINDOWS_BLOGGER_MVP_GUIDE.md)를 따른다. 이 문서는 가이드 작성 이후 확인된 결과를 기록한다.

## 성공

| 단계 | 관찰 결과 |
|---|---|
| 로컬 실행 | Python 3.12.10 가상환경에서 Streamlit 실행 성공 |
| Mock 흐름 | Mock 검색 결과 표시 및 Mock 원고 생성 성공 |
| Google Cloud | 프로젝트 생성 및 Blogger API 활성화 완료 |
| 계정 연결 | Desktop OAuth 인증 성공, 앱의 상태가 ‘연결됨’으로 표시 |
| 대상 선택 | Blogger 블로그 목록 조회 성공, **KOJ AI Portfolio** 선택 |
| 전송 전 확인 | 테스트 원고의 최종 전송 미리보기 확인 |
| 초안 생성 | 비공개 초안 1건 저장 성공, API 응답 상태 `DRAFT`, 초안 ID `3723937436844788831` |
| 관리자 화면 확인 | 해당 글이 ‘임시보관’ 상태임을 직접 확인했으며 기존 임시보관 글도 유지됨 |

## 미검증

- 인증 취소·만료·재연결
- 프로그램 재시작 후 인증 상태
- 원고 수정 시 승인 초기화의 Windows 실사용 동작
- 네트워크 오류 및 전송 결과 불확정 시 대응
- 장시간 운영 안정성
- 실제 외부 자료 수집과 AI 원고 생성
- 공개 게시 및 예약 게시

## 알려진 제한사항

- Google의 Blogger OAuth 권한에는 쓰기 권한이 포함된다. MVP의 전송 경로는 `isDraft=true`로 제한된다. [OAuth 계약](BLOGGER_OAUTH.md) · [초안 전송 계약](BLOGGER_DRAFT.md)
- 앱의 중복 전송 차단은 현재 세션 범위에 적용된다. 전송 결과가 불확정이면 Blogger 관리자 화면에서 생성 여부를 먼저 확인한다. [UI 보호 정책](BLOGGER_UI.md)
- 기존 Linux 전체 오프라인 회귀는 602건 중 601건 통과, AppTest 시간초과 1건이다. 해당 테스트는 단독 실행 3회 모두 통과했으며 시간초과 원인은 미확정이다. [Windows 가이드의 검증 범위](WINDOWS_BLOGGER_MVP_GUIDE.md#1-확인된-코드와-검증-범위)

## MVP 완료 조건과 남은 검증

**Windows 기본 시연 경로의 완료 조건을 충족했다.** 로컬 실행과 Mock 원고 생성부터 실제 OAuth 연결, 대상 선택, 최종 미리보기, 비공개 초안 1건 생성 및 관리자 화면 확인까지 이어졌다.

Windows에서 반복 사용을 검증하려면 인증 수명과 재시작, 원고 변경 시 승인 해제, 통신 실패, 장시간 동작을 추가로 확인해야 한다. 실제 자료 수집 및 AI 원고 생성은 이번 Mock 기반 실사용 검증과 별도다. 공개 게시와 예약 게시는 비공개 초안 MVP의 완료 범위 밖이다.
