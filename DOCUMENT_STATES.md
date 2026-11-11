# 자료별 원문 수집 상태 (v0.3-3C-1)

검색 결과는 기존 `SearchResult`에 그대로 유지합니다. 원문 수집 기록은
`document_state.py`의 별도 상태 묶음(`document_states`)으로 관리합니다.
상태 기록이 검색 결과의 `original_access_status`나 `evidence`를 변경하지 않습니다.

## 화면과 상태

- `not_attempted`: 미시도
- `succeeded`: 원문 확보. Mock은 반드시 **Mock 원문 확보 (실제 원문 아님)**으로 표시
- `failed`: 수집 실패. TLS 오류 코드·범주·실패 단계 등 기존 진단 정보 보존
- `blocked`: 수집 불가 또는 차단

자료마다 수집 버튼과 결과를 표시합니다. 앱의 버튼은 Mock 수집만 실행합니다.
Tavily 자료에서는 실제 수집 비활성 사유만 기록하고 DNS/HTTP 수집기를 호출하지 않습니다.
개별 Mock 수집 예외는 해당 자료의 실패로 기록하며 다른 자료와 원고 편집은 계속할 수 있습니다.
자동 재시도는 없습니다.

## 저장 구조와 범위

기존 작업 JSON의 `v0.2` 안에 선택 항목을 추가합니다.

```text
document_states:
  version: 1
  work_id: 작업 식별자
  search_run_id: 검색 실행 식별자
  results:
    [공급자·자료 ID·URL 조합의 SHA-256]:
      source_id, provider, url
      state
      attempts:
        - attempt_id, recorded_at
          document: FetchedDocument의 메타데이터
evidence_revision: 수집 상태 묶음의 SHA-256
evidence_review_required: true
evidence_verification_status: insufficient
publication_ready: false
```

시도 기록에는 원문 바이트(`content_base64`)나 검색 요약을 복사하지 않습니다.
원문 해시·경로·수집 방식·오류 등 메타데이터만 저장합니다. 로드 과정에서 저장된
원문 경로를 자동으로 열지 않습니다. 실제 수집 성공 기록을 불러와도 파일 존재나
해시를 재확인한 것으로 간주하지 않고 `unconfirmed_reference`로 표시합니다.
Mock 기록은 `mock_fixture`입니다.

검색을 새로 실행하면 새 검색 실행 ID와 미시도 상태를 만듭니다. 같은 실행 내
시도 이력은 누적하지만 이전 검색 실행 이력 전체를 보관하는 기능은 없습니다.
새 작업 저장 시 상태 묶음을 새 작업 ID로 복사하며 기존 파일은 수정하지 않습니다.
불러오거나 기존 원고를 저장할 때 작업·자료 식별자가 다르면 거부합니다.

기존 스키마 버전은 유지하며, 새 중첩 상태 구조만 버전 1을 가집니다.
원문 상태 항목이 없는 기존 JSON은 메모리에서 미시도 상태로 시작합니다.
불러오기만으로 기존 JSON을 다시 쓰지 않습니다. 명시적으로 저장할 때만 새 항목을 기록합니다.

## 서로 독립적인 세 상태

1. 사용자 승인: 기존 원고 버전 해시와 연결합니다. 수집 상태나 검색만 바뀌면
   승인 기록은 유지합니다. 원고·제목·주제·참고자료가 바뀌면 기존 규칙대로 무효화합니다.
2. 근거 검증: 수집 상태 변경 시 `evidence_revision`이 바뀝니다. 현재 실제 원문
   사실 검증기와 근거 재검토 완료 기능은 미구현이므로 항상
   `evidence_review_required=true`, `evidence_verification_status=insufficient`입니다.
   기존 **원고 재검증** 버튼은 Mock 규칙만 확인하며 이 상태를 해제하지 않습니다.
3. 게시 가능 여부: 현재 `publication_ready=false`를 유지합니다. 사용자 승인이나
   Mock 검증 결과만으로 게시 가능 상태가 되지 않습니다. 게시 기능 자체도 없습니다.

저장된 JSON에 임의로 완료/게시 가능 플래그를 설정하면 검증 오류로 거부합니다.
실제 원문 수집 UI 연결, 안전한 원문 참조 재확인, 사용자 문서 가져오기, 실제 근거
검토 완료 처리는 후속 단계입니다. 기존 TLS/HTTP 수집기와 보안 정책은 변경하지 않습니다.

## 오프라인 테스트

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

신규 테스트는 `tests/test_document_state.py`에 있습니다. 가짜 수집 실패·TLS 오류·
검색 공급자를 사용하며, Streamlit AppTest의 저장 대상은 임시 디렉터리입니다.
사용자 JSON과 운영 Tavily 원장을 테스트 입력이나 저장 대상으로 사용하지 않습니다.
전체 테스트 실행 전후에 운영 `data` 파일들의 내용이 같은지도 확인했습니다.
