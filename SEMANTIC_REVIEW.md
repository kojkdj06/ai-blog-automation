# v0.4-4B AI 의미 대조 (독립·메모리 전용)

> **2026-12-23:** 이 문서는 옛 OpenAI 경로로 만들 때의 설계 기록이다. OpenAI 코드(`openai_*.py`)는 지웠고, 지금은 `gemini_operating.py`가
> 같은 요청 구성·동의·인용 검증 규칙으로 Gemini 무료 모델에만 보낸다. 현재 기준은 docs/OPERATION_NOTES.md를 따른다.

## 권한과 범위

AI는 원고와 등록 원문의 제한된 문맥을 비교하는 보조자다.
`supports_in_context`는 제공 문맥에서 뒷받침하는 것으로 보인다는 뜻이며
사실 검증 완료가 아니다. 모든 결과에 로컬 코드가 `status=needs_review`,
`human_review_required=True`, `publication_ready=False`를 부여한다.
기존 Mock 검증, 사용자 승인, 저장/복구, 수정 이력, 게시 정책을 변경하지 않는다.
결과를 기존 `verification`이나 작업 JSON에 넣지 않는다. UI·승인·영속 저장은 4C다.

## 인터페이스와 전송 동의

- `semantic_review.build_request(review, draft, sources, title='', *, selections, model,
  context_radius=120, provenance=None)`: 순수 함수. 최신 4A `validate_review()`를
  통과한 입력에서 별도 요청을 구성한다. 원고·자료·4A 결과를 변경하지 않는다.
- `openai_review.prepare_review(...)`: `OPENAI_REVIEW_MODEL`을 읽어 실제 호출과
  같은 요청 미리보기를 만든다. API 키를 읽거나 API에 접속하지 않는다.
  `provenance_root`를 명시한 경우에만 선택 자료의 로컬 원본을 읽기 전용으로 검사한다.
- `validate_consent(prepared, allow_network=..., consent_revision=...)`: 허용값은
  정확히 `True`, 동의 버전은 현재 `prepared['request_revision']`이어야 한다.
- `run_review(...)`: 미리보기와 동일한 원고·자료·선택·문맥을 명시적으로 전달하고
  `allow_network=True`, `consent_revision=...`을 제공해야 한다. 요청을 새로 구성해
  동의 버전을 확인한 뒤 최대 1회 POST한다. 자동 재시도는 없다.
- `parse_response(raw, prepared)`: 완료 응답·구조·대상·인용을 모두 검증한다.
- `validate_result(result, prepared)`: 현재 입력으로 새로 만든 prepared와 메모리
  결과를 대조한다. 과거 prepared를 다시 전달하면 현재성 검사를 대신할 수 없다.

`selections`는 `{sentence_id: [candidate_id, ...]}` 형태다. 주장 1~3개와 각 주장에
속한 후보 1~3개를 명시적으로 선택한다. 후보 없는 문장만 빈 목록을 허용하며
로컬 `insufficient_evidence`로 처리하고 AI에 보내지 않는다. 전부 후보가 없으면
`execution=local_only`, 전송 0회다. 모델 설정·버전 확인 계약은 로컬 실행에도 유지한다.
동의 화면·전송 미리보기의 실제 사용자 확인은 4C 책임이며 이 단계는 내부 검증만 제공한다.

요청 버전은 최종 HTTP 본문(모델·지시문·JSON 스키마·출력 옵션·모든 전송 문자열)과
로컬 후보 없음 결과에 연결한다. 문맥 반경·후보 순서·모델·원고·자료·제목이 바뀌면
기존 동의를 재사용할 수 없다. AI에는 입력 버전 `input_revision`을 보내고 응답에서
같은 값을 요구한다. 전체 요청의 동의 버전은 로컬에서 별도로 관리한다.
동의 문자열은 서명된 사용자 인증이나 일회성 사용권이 아니다. 호출자가 실행을 다시
요청하면 새 과금이 가능하다. 4C는 미리보기 후 동의를 받고 중복 클릭을 통제해야 한다.

## 모델과 공식 규격 확인

2026-11-16 공식 문서 확인 (문서 조회만 수행, 실제 API 호출 없음):

- [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs):
  Responses의 `text.format`에 `type=json_schema`, `name`, `schema`, `strict=true` 사용.
  모든 객체 필드는 required, `additionalProperties=false`를 적용한다.
- [GPT-4.1 mini](https://developers.openai.com/api/docs/models/gpt-4.1-mini):
  Responses 및 Structured Outputs 지원 확인.
- [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna):
  Responses 및 Structured Outputs 지원 확인.

환경변수 `OPENAI_REVIEW_MODEL`은 필수이며 기본 모델·`OPENAI_MODEL` 대체 경로가 없다.
문서로 기능 지원을 확인한 정확한 ID `gpt-4.1-mini`, `gpt-6-luna`만 현재 허용한다.
다른 모델/스냅샷은 지원되지 않는다고 단정하는 대신 **지원 미확인**으로 호출 전 차단한다.
추가하려면 공식 문서·옵션 지원을 먼저 확인하고 허용 목록과 회귀 테스트를 갱신한다.
특히 구형 snapshot은 deprecated 표기가 있어 자동 허용하지 않는다.
계정 접근 권한·실제 응답 호환성·가용성·가격은 미검증이며 실제 시험 전 확인해야 한다.
`OPENAI_API_KEY`만 인증 헤더에 사용한다. 키는 요청 본문·결과·로그·세션·파일에 넣지 않는다.

## 전송 범위와 상한

- 주장 최대 3개, 주장당 일반/보류 후보 최대 3개. 제외 후보 승격·임의 후보 생성 금지.
- 주장당 서로 다른 자료 후보 조합 최대 3쌍 (전체 최대 9쌍).
  4A `source_conflicts`에 없더라도 비교하며, 동일 자료 내부 후보 쌍은 보내지 않는다.
- 기본 원문 구절 ±120자, 명시적 `context_radius=400`에서 ±400자.
  4A가 검증한 정확한 구간을 사용한다. 경계에서 잘리며 모든 위치는 Python 문자
  인덱스, end 미포함이다. 동일 경계 구간은 4A의 중복 제거 결과를 그대로 찾는다.
- 원고 문장·제목, 후보 ID·자료 ID·해시·자료 제목·분류, 정확한 구절과 선택한
  문맥 1개만 전송한다. 제목은 사업 동일성 검토용 불신 입력이다.
  원문 전체 필드·URL·로컬 경로·헤더·쿠키·검색 메모·이력·키는 첨부하지 않는다.
  짧은 원문은 제한된 구절/문맥에 전체가 포함될 수 있다.
- 최종 요청 UTF-8 **64KiB**, HTTP 응답 **256KiB**, 의미 JSON **32KiB**.
  지시문·스키마·메타데이터·JSON 이스케이프도 요청 크기에 포함한다.
  초과 시 실패하며 후보·본문을 조용히 잘라 보내지 않는다.
- 출력 토큰 **4,000**, 연결/읽기 타임아웃 **30초**, 단일 고정 Responses POST,
  리디렉션·도구·자동 재시도 없음. 전체 벽시계 30초 보장은 아니다.
  추론 토큰 때문에 출력이 미완료될 수 있으며 전체 실패 처리한다.

`openai_transport.post_response()`만 생성·검토에서 공유한다. 기존 `openai_writer`
공개 인터페이스와 생성용 지시문·파서·오류 계약은 유지한다. 추가 의존성은 없다.

## 출력 계약과 검증

AI JSON의 최상위 필드는 `version`, `input_revision`, `assessments`, `source_relations`다.
각 평가는 `sentence_id`, `candidate_id`, `outcome`, `missing_dimensions`, `citations`,
`reason`을 요구한다. 모든 평가·자료 쌍을 정확히 한 번 반환해야 한다.

- outcome: `supports_in_context`, `omits_qualifications`, `contradicts_in_context`,
  `insufficient_evidence`, `undetermined`.
- 누락 차원: `business`, `target`, `period`, `amount`, `conditions`.
  주 판정이 `omits_qualifications`일 때만 비어 있지 않은 중복 없는 누락 목록을 요구한다.
- 자료 쌍: `sentence_id`, `left_candidate_id`, `right_candidate_id`,
  `business_relation`, `scope_relation`, `content_relation`, `citations`, `reason`.
  사업/범위는 각각 same/different/undetermined다. 내용 관계는
  consistent/potential_conflict/undetermined이며 사업과 범위 모두 same이 아니면
  내용 일치·충돌 판단을 보류해야 한다. AI의 same도 사람의 확인 대상이다.
- 모든 AI 평가에는 최소 1개 인용이 필요하다. 자료 쌍은 양쪽 후보의 인용이 필요하다.
  인용 필드: `candidate_id`, `source_id`, `start`, `end`, `text`.
  인용은 해당 후보의 전송 문맥 안에 있어야 하고 정확한 부분 문자열과 일치해야 한다.
  반복 문장/후보는 `(sentence_id, candidate_id)`로 구별한다.

중복 JSON 키, 알 수 없는 필드(verified/승인 필드 포함), 잘못된 자료형·상태·ID,
누락/중복 평가·자료 쌍, 범위 밖/변조된 인용, 과도한 중첩·응답 크기를 거부한다.
Responses 전체 및 assistant 메시지가 completed여야 하고 거절·미완료는 전체 실패다.
reasoning은 원고/결과로 사용하지 않는다. 도구 출력·비텍스트·여러 본문 JSON은 거부한다.
오류 문구는 고정 문구만 사용하고 원문·키·응답 전문을 로그나 예외에 포함하지 않는다.

반환 결과는 원고와 별도이며 `ai_result`, `local_results`, `request_revision`, `model`,
로컬 안전 플래그, `execution`, `source_observations`를 포함한다. 전송 중 입력·모델이
바뀌면 결과를 폐기한다. 4C는 표시/사용 전에도 새 요청으로 validate_result를 실행해야 한다.

## 원본 추적과 남은 위험

기본은 현재 등록 원문 비교이며 원본 추적 상태는 not_checked다.
`provenance_root`를 명시하면 기존 읽기 전용 `check_web_provenance()`를 사용한다.
원본 손상·누락·참조 불일치·검증 오류는 전송을 차단한다. 정상 수동 자료의
not_available은 허용한다. modified_since_registration은 입력과 반환 source_observations에
보존하여 등록 원문이 원래 수집본과 다르고 추가 확인이 필요함을 숨기지 않는다.
디스크 상태 관찰은 출처 인증·미래 불변 보장이 아니다. 실제 사용자 파일은 테스트에서 읽지 않는다.

입력 속 지시문은 시스템 지시와 분리하고 도구를 제공하지 않지만 프롬프트 주입이나
AI 의미 오판을 완전히 방지하지는 못한다. 인용 일치는 의미적 타당성이나 사실성의 증명이 아니다.
짧은 발췌에도 개인정보가 포함될 수 있다. 위치를 깨뜨리는 자동 비식별화는 하지 않으므로
4C에서 전송 범위 미리보기·민감 자료 제외·명시적 동의를 제공해야 한다.
API 사용량에 따른 과금이 가능하며 별도 예산 원장은 추가하지 않는다.
store=false는 공급자의 모든 보관 정책을 배제하지 않는다.

## 테스트

가상 AI 응답·Fake HTTP와 임시 가상 원본만 사용한다. 외부 접속은 기존 오프라인
runner로 차단한다. 계약 테스트는 안전한 입력 전달·응답 검증·실패 시 불변성을
검증하며 **실제 모델의 의미 판단 정확성을 증명하지 않는다**.

```text
python -B tests/run_offline.py test_semantic_review test_openai_review test_openai_writer
python -B tests/run_offline.py
```

2026-11-16 Linux / Python 3.12.14 / Streamlit 1.66.1 검증 결과:
신규 29개 포함 관련 테스트 83개 통과, 최종 전체 오프라인 522개 통과
(기존 493 + 신규 29), 실패 0, 건너뜀 0. 데이터 불변·공백 검사 통과.
초기 자체 스키마 검사기의 enum 문자열 길이 처리 오류는 수정 후 재검증했다.
실제 API·계정 권한·Windows 실사용은 검증하지 않았다.


## PR #12 병합 전 최소 보완

실제 AI 전송 대상에는 **원고 제목, 선택한 주장 원문, 자료 제목, 정확한 근거 구절,
선택한 주변 문맥**이 포함된다. ID·해시·문자 위치 등의 연결 정보도 포함된다.
4C는 이 모든 사용자 콘텐츠를 **전송 전에** 사용자에게 보여주고 확인·동의를 받아야 한다.
단순히 전송 범주의 이름만 표시하거나 원문 제목·자료 제목을 미리보기에서 생략하지 않는다.
문맥·선택·모델이 바뀌면 미리보기와 동의 버전을 함께 갱신해야 한다.

잘못된 UTF-8 HTTP 응답은 `parse_response()`의 기존 ValueError 처리로 고정된
`SemanticReviewError`로 변환된다 (`UnicodeDecodeError`는 ValueError의 하위 유형).
`raise ... from None`으로 내부 디코딩 예외가 일반 traceback에 표시되지 않는다.
직접 호출과 run_review 경유 호출을 별도 회귀 테스트로 확인한다. 런타임 오류 처리나
API 계약은 변경하지 않는다. Python 내부 예외 문맥을 디버거로 강제로 열람하는 것까지
데이터 제거를 보장하지는 않으며, 호출자는 예외 객체 내부 문맥·로컬 변수를 로깅하지 않아야 한다.

최소 보완 후 검증: 신규 UTF-8 회귀 테스트 2개(직접/경유 각 1개), 관련 44개 통과,
전체 오프라인 524개 통과, 실패 0, 건너뜀 0. Linux / Python 3.12.14.
데이터 불변·git diff --check 통과. 실제 API 호출 없음.
