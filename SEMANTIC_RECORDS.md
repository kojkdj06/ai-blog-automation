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

## 4C-2B 주의 사항

2A는 app/storage/recovery/semantic_session과 연동하지 않는다. 2B에서 선택 필드·
검증·복구 허용 목록을 함께 연결하고, 기존 파일 부재는 빈 기록으로 처리해야 한다.
세션 reset에서 보관 기록과 실행 임시 상태를 분리해야 한다. 복구 시 기록은 과거
열람용으로만 복사하며 동의·실행·현재 사람 확인·승인은 초기화한다. 기존 원본 파일은
수정하지 않고 트랜잭션 실패/중단 시 기존 편집 상태를 보존해야 한다.
사용자 확인 후 별도의 보관 동작, 중복 추가 방지, 한도 안내가 필요하다.
2B 통합과 Windows 저장/복구 검증은 별도 승인 후 진행한다.

## 검증

가상 자료와 가상 AI JSON을 사용하며 실제 API 호출은 하지 않는다.
`python -B tests/run_offline.py test_semantic_records` 및 전체 오프라인 runner 사용.
테스트 통과는 기록 계약을 검증하며 실제 AI 의미 판단 정확성을 증명하지 않는다.

2B의 파일 읽기 계층은 JSON 파싱 전 바이트 크기 상한과 중복 JSON 키 거부도 별도로
적용해야 한다. 이 모듈은 이미 파싱된 Python 객체를 받으므로 파서에서 소실된
중복 키를 사후 검출할 수 없다. 구버전 앱이 새 필드를 보존하며 다시 저장하는
양방향 호환성도 이번 모듈만으로 보장하지 않는다.

## 실행 결과 (2026-11-16)

Linux / Python 3.12.14 / Streamlit 1.66.1. 신규 11개 및 관련 42개 통과.
전체 552개 실행: 1차 551개 통과/기존 UI 1개 3초 시간 초과, 2차 550개 통과/
기존 UI 2개 3초 시간 초과 (모두 skip 0). 해당 3개는 단독 재실행에서 통과했다.
신규 기록 테스트 실패는 없었으나 단일 전체 실행의 전부 통과는 확인하지 못했다.
기존 UI 코드/테스트/시간 제한은 수정하지 않았고 원인 확정은 후속 검증 과제다.
데이터 불변·공백·자격 증명 패턴 검사 통과. 실제 API 호출 없음.
Draft PR로 검토하고 기존 UI 시간 초과의 재현성/실행 환경을 확인한 뒤 병합을 판단한다.
