# v0.4-4C-2A 순수 AI 검토 기록 계약

사람이 확인한 AI 결과를 별도 동작으로 보관하는 C+B 정책이다. 이 단계는 독립
Python 객체만 생성·검증하며 Streamlit, 환경변수, 파일, 네트워크, 시각/UUID 생성에
의존하지 않는다. UI/수동 저장/자동 저장/복구와 연결하지 않는다.

## 공개 함수

- `create_record(result, review, draft, sources, title='', *, selections, model,
  record_id, created_at, origin_work_id, confirmed_at, confirmed_revision,
  context_radius=120, provenance=None)`
  당시 입력으로 기존 build_request/validate_result를 재사용한다. 확인 버전은 해당
  요청 버전과 같아야 한다. AI 실행 결과만 보관하며 로컬 후보 없음 결과는 AI 기록으로
  만들지 않는다. UUID와 시간대 포함 시각은 호출자가 명시적으로 주입한다.
  confirmed_revision은 사람 확인 연결용이며 API 전송 동의가 아니다. 실제 사람이
  확인했는지 인증하는 기능은 없으며 2B UI가 그 동작을 보장해야 한다.
- `record_sha256(record)`: record_sha256 필드만 제외한 정렬 키·UTF-8·공백 없는
  JSON의 SHA-256. 본문 공백·줄바꿈·Unicode를 다시 정규화하지 않는다.
- `validate_record(record)`: 엄격한 허용 필드/자료형/버전/UUID/시각/상한/해시 검사,
  저장 문맥에서 인용 위치·문자열 확인, 자료 쌍/중복 대상/누락 평가 검사.
  4B의 parse_response를 메모리 내부 검증에만 재사용하며 실행 가능한 HTTP 요청을
  생성하거나 API에 접속하지 않는다.
- `validate_records(bundle=None)`: `{version:1, records:[...]}` 검증. 구버전 작업의
  선택 필드 부재(None)는 빈 묶음을 반환한다. 원래 파일을 쓰거나 변경하지 않는다.
- `append_record(bundle, record)`: 새 복사본에 추가. 중복 ID/한도 초과는 실패하며
  기존 기록을 자동 교체·삭제·절단하지 않는다. 같은 ID를 다시 추가해도 명시적으로 거부한다.
- `evaluate_currentness(record, draft, sources, title='')`: 기록 자체를 먼저 검증한 뒤
  현재 원고/제목/자료 revision을 대조한다. 일치하면 4A를 재생성하여 문장·후보·자료 해시·
  문맥의 정확한 부분 문자열과 경계를 다시 확인한다. 불일치는 historical_unconfirmed다.
  항상 status=historical, human_review_required=True, publication_ready=False다.

모든 반환 객체는 입력과 분리된 복사본이다. 기존 알고리즘/API 계약을 변경하지 않는다.

## 기록 JSON (version=1)

최상위 고정 필드:
`version, record_id, created_at, origin_work_id, model, review_algorithm,
semantic_algorithm, prompt_sha256, schema_sha256, draft_title, input_binding,
claims, source_pairs, ai_result, confirmed_at, record_sha256`.

- input_binding: 원고·제목 SHA-256, 자료 revision, 4A context_revision.
- claims: 선택 문장의 ID·위치·텍스트와 후보. 후보에는 source_id/본문 해시/자료 제목,
  분류, 근거 구절 위치, 선택 문맥의 반경·위치·텍스트, 당시 원본 추적 관찰을 보존한다.
- excerpt 텍스트는 context에서 복원하므로 중복 저장하지 않는다. 짧은 원문은 문맥에
  전체가 포함될 수 있으나 별도의 원문 전체/전체 작업/4A 보고서를 붙이지 않는다.
- ai_result: 4B의 version/input_revision/assessments/source_relations 구조. 판단·짧은
  이유·누락 차원·인용·자료 관계를 보존한다. 정확한 인용은 전송 문맥 안에 있어야 한다.
- 원래 작업 ID는 역사적 귀속 정보다. 새 복구 작업 ID로 조용히 재기록하지 않는다.
- 당시 사람 확인 시각을 보존하되 현재 세션의 확인·승인·API 동의로 복원하지 않는다.

전체 HTTP 요청/응답, 인증 정보, 로컬 경로, API 동의, 실행 상태, 재요청 권한,
publication_ready 등 권한 필드는 허용하지 않는다. 당시 모델 ID는 과거 식별자이지
현재 모델 설정/접근 권한이 아니다. 입력에 개인정보가 있으면 문맥·AI 설명에도 남을 수 있다.

## 한도와 오류

기록 3개, 개별 UTF-8 canonical JSON 128KiB, 묶음 전체 384KiB (묶음 외피 포함).
직렬화 이전 복잡도(깊이 24, 노드 20,000)와 문자열, 직렬화 중 누적 바이트를 제한한다.
개별 128KiB 기록 3개가 묶음 외피 때문에 전체 한도를 넘으면 역시 거부한다.
2B는 실제 저장 JSON의 pretty 직렬화와 복구 전체 16MiB 예산도 별도로 고려해야 한다.

고정 문구의 SemanticRecordError로 계약 오류를 보고하고 크기/개수/복잡도는
하위 SemanticRecordLimitError로 구분한다. 한도 초과 시 기존 묶음 불변이며 부분 기록을
반환하지 않는다. 버전/프롬프트/응답 스키마가 지원 범위를 벗어나면 자동 변환하지 않는다.
현재 v1은 현재 claim_review_v1/semantic_review_v1과 확인된 프롬프트/스키마 해시를
지원한다. 향후 변경 시 과거 검증기를 버전별로 보존하거나 명시적 마이그레이션해야 한다.

## 무결성의 한계

SHA-256은 내부 변경 탐지용이며 비밀키 서명/AI 응답 인증/사람 신원 증명이 아니다.
내용과 해시를 함께 다시 만들 수 있는 공격자의 위조를 방지하지 못한다.
원문 전체를 보존하지 않으므로 과거 문맥이 당시 원문 전체 해시에 속했는지 독립적으로
완전히 입증할 수 없다. 기록 자체 검증은 문맥 내부 인용과 일관성을 확인한다.
현재 입력이 일치할 때만 현재 등록 원문/4A와 다시 연결하며 일치하지 않으면 과거
기록으로만 표시한다. 현재성 일치, source hash 일치, 사람 확인도 사실 검증이 아니다.
당시 unchanged 같은 원본 관찰값은 현재 디스크 상태가 아니며 파일을 자동 조회하지 않는다.

## 4C-2B 저장·복구 연동

현재 AI 결과를 사람이 확인한 후 별도 버튼으로 과거 기록에 추가한다. 수동 저장 또는
기존 자동 저장 조건을 충족한 복구 스냅샷의 `v0.2.ai_review_records`에 선택적으로 포함한다.
기록 없는 파일은 그대로 읽을 수 있다. 복구하면 새 작업 ID를 부여하면서 과거 기록의
원래 작업 ID와 해시는 유지한다. AI 실행·동의·현재 확인 및 Blogger 승인은 복구하지 않는다.
지원하지 않는 과거 기록의 자동 변환이나 삭제는 수행하지 않는다.

작업 파일 읽기와 수동 저장의 실제 UTF-8 JSON 상한은 16MiB이며, JSON 읽기에서 중복 키를
거부한다. 지원 한도보다 큰 기존 파일을 열거나 덮어쓰지 않는다. 과거 버전의 앱에서
작업을 다시 저장하면 이 선택 필드가 보존되지 않을 수 있다.
보관 기록에는 원고 문장과 근거 문맥이 포함되므로 작업 파일을 공유하기 전에 확인한다.

## 검증

가상 자료와 가상 AI JSON을 사용하며 실제 API 호출은 하지 않는다.
`python -B tests/run_offline.py test_semantic_records` 및 전체 오프라인 runner 사용.
테스트 통과는 기록 계약을 검증하며 실제 AI 의미 판단 정확성을 증명하지 않는다.

이 모듈은 이미 파싱된 Python 객체를 받으므로 중복 JSON 키는 파일 읽기 계층에서 거부한다.

## 실행 결과 (2026-11-16)

Linux / Python 3.12.14 / Streamlit 1.66.1. 신규 11개 및 관련 42개 통과.
전체 552개 실행: 1차 551개 통과/기존 UI 1개 3초 시간 초과, 2차 550개 통과/
기존 UI 2개 3초 시간 초과 (모두 skip 0). 해당 3개는 단독 재실행에서 통과했다.
신규 기록 테스트 실패는 없었으나 단일 전체 실행의 전부 통과는 확인하지 못했다.
기존 UI 코드/테스트/시간 제한은 수정하지 않았고 원인 확정은 후속 검증 과제다.
데이터 불변·공백·자격 증명 패턴 검사 통과. 실제 API 호출 없음.
Draft PR로 검토하고 기존 UI 시간 초과의 재현성/실행 환경을 확인한 뒤 병합을 판단한다.

## PR #14 보완 정책

기록 구조·내용 해시·내부 인용 검증에 실패하면 SemanticRecordError로 거부한다.
구조적으로 정상인 기록이 현재 후보 검색/문장/자료/문맥과 연결되지 않으면 예외 대신
historical_unconfirmed를 반환한다. input_match는 해시뿐 아니라 현재 근거 연결까지
성립한 경우에만 true다. 현재 입력 자체가 잘못된 자료형/잘못된 자료 계약이면 여전히
고정 오류다. 위 경우 모두 과거 기록이며 승인·게시 권한은 생기지 않는다.

v1 지원 프로필은 코드의 고정 V1_PROMPT_SHA256, V1_SCHEMA_SHA256 및
claim_review_v1/semantic_review_v1로 제한한다. 레코드 형식/묶음 버전 또는 프로필이
미지원이면 UnsupportedSemanticRecordError(SemanticRecordError 하위 유형)로 구분한다.
실행 중인 4B 프롬프트/스키마가 이 고정 프로필과 달라도 같은 오류로 중단한다.
따라서 향후 프롬프트가 바뀌었을 때 기존 기록을 새 규칙으로 조용히 재해석하지 않는다.
기존 버전 전용 검증기를 유지하는 후속 설계 없이는 자동 읽기/마이그레이션을 지원하지 않는다.
파일을 삭제·수정하지 않으며 2B는 미지원 기록과 손상 기록을 구분해 안내해야 한다.

공개 함수는 유효하지 않은 입력의 ValueError/TypeError/KeyError/AttributeError/
OverflowError/RecursionError를 고정 SemanticRecordError로 변환하고 하위 오류 유형은
보존한다. 실행 제어 BaseException은 잡지 않는다. 재해시한 변조도 인용/필드/자료형/
입력 버전 검증으로 거부하지만 모든 데이터와 해시를 일관되게 위조하는 공격을 인증할
수 있다는 의미는 아니다.

기존 UI 시간 초과 조사에서 3초는 테스트 전체가 아니라 개별 AppTest.run의 제한이다.
이전 전체 2회의 실패 유형은 모두 RuntimeError: AppTest script run timed out after 3(s)였다.
이전 로그는 개별 테스트 총 시간을 저장하지 않아 당시 총 시간을 정확히 복원할 수 없다.
새 재현 실행과 전체 실행은 runner의 --timings-json으로 개별 시간을 수집하며 기존 UI/
테스트 코드/시간 제한은 바꾸지 않는다. 재현되지 않는 시간 초과의 원인을 환경 문제로
확정하지 않고 실행 부하·순서 의존 가능성을 남긴다.

### 기존 UI 3건 재현 조사

|테스트|과거 전체 실행의 실패|이번 묶음 재실행 1|이번 묶음 재실행 2|
|---|---|---:|---:|
|web_import: URL/text confirmation|1차: 개별 run 3초 timeout|3.173초 통과 (14 runs)|1.934초 통과 (14 runs)|
|recovery_autosave: manual load disables|2차: 개별 run 3초 timeout|1.869초 통과 (9 runs)|1.782초 통과 (9 runs)|
|v022: changed inputs/external change|2차: 개별 run 3초 timeout|2.200초 통과 (8 runs)|2.008초 통과 (8 runs)|

위 시간은 테스트 전체 시간이다. 총 시간이 3초를 넘는 것만으로 timeout은 아니다.
두 묶음 실행 모두 3개 통과/실패·timeout·skip 0. 과거 두 전체 실행 시간은
277.962초/421.280초이며 당시 실패한 각 테스트 총 시간은 기록되지 않았다.
현재 재현 범위에서는 timeout이 재현되지 않았으나, 과거 실패가 없었던 것으로
취급하거나 환경 탓으로 확정하지 않는다. 기존 timeout 3초를 그대로 유지했다.

### 보완 후 최종 검증 결과

Linux / Python 3.12.14 / Streamlit 1.66.1. 신규 5개 추가로 기록 테스트 16개 통과,
관련 47개 통과. 전체 예상 557개 중 실제 547개 실행: 544개 통과/개별 UI timeout 3개,
추가로 SavePolicyTests.setUpClass timeout 1건으로 클래스 10개 미실행. skip 0.
전체 실행은 실패이며 통과로 바꾸어 보고하지 않는다. timeout은 모두 기존 3초 제한이다.

이번 전체에서 과거의 UI 3건은 통과했고 각각 웹 수집 2.291초, 자동 저장 2.318초,
기존 저장 1.056초였다. 대신 document_state 2건(총 10.549/8.803초), provenance 1건
(총 6.974초), save_policy 준비 단계에서 timeout이 발생했다. 준비 단계 전체 시간은
runner per_test에 별도 기록되지 않으며 개별 run 3초 timeout만 확인할 수 있다.
전체 실행 시간 317.133초, 벽시계 322.090초. 데이터 불변 검사 통과.

새 timeout 경로 3개와 누락된 SavePolicy 클래스 10개를 동일 3초 제한으로 별도
재실행한 13개는 모두 통과했다. 원인은 확정되지 않았다. 큰 묶음의 실행 부하나
테스트 순서/실행기 상태 의존성은 후속 조사 과제다. 이 PR에서 기존 UI 코드나
테스트를 수정하거나 시간 제한을 늘리지 않았다. Draft 상태를 유지한다.
