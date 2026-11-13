# v0.4-3A HTML 본문 추출

`html_extraction.extract_html(raw: bytes)`는 파일·네트워크 접근 없이
`ExtractedHTML(title, text, encoding, raw_sha256, text_sha256, position_unit)`를 반환합니다.
`title`은 첫 HTML title 요소이며 없거나 비어 있으면 None입니다. h1이나 URL로 만들지 않습니다.

- 기본 입력 상한: HTML 2MiB, 결과 본문 UTF-8 256KiB, 제목 UTF-8 8KiB.
- 파서 이벤트 100,000개, 중첩 깊이 256개 초과는 실패합니다.
- UTF-8(선택적 BOM), 명시된 EUC-KR/CP949 및 Python이 인식하는 해당 별칭만 지원합니다.
- 초기 4,096바이트의 head 영역/본문 시작 이전 meta charset 또는
  http-equiv Content-Type 선언을 사용합니다. 없으면 UTF-8입니다.
- 미지원·충돌·늦은 비호환 선언과 디코딩 손상은 실패하며 다른 인코딩으로 재시도하지 않습니다.
- script/style/noscript/nav/navigation/footer/header/aside/template/iframe/object 등과
  hidden, aria-hidden=true, 탐색 역할의 영역은 제외합니다. 외부 리소스를 읽거나 JS/CSS를 실행하지 않습니다.
- 엔티티는 문자로 변환하고 일반 공백을 정리합니다. 블록 요소는 빈 줄로 구분합니다.
- CSS 표시 상태나 DOM의 생략 태그 복구를 재현하지 않으며, 의미 기반 기사 추출이 아닙니다.
  header에 들어간 기사 제목 등 유용한 내용도 제외될 수 있습니다. pre의 원래 공백도 보존하지 않습니다.
- 빈 본문은 `HTMLExtractionError(code='empty')`, 크기·복잡도 초과는 `limit`,
  인코딩 선언 문제는 `encoding`, 디코딩 손상은 `decode`입니다. 메시지는 입력 내용·경로를 포함하지 않습니다.

## v0.4-3B 연결 계약

HTTPDocumentFetcher의 성공 여부·HTML MIME·바이트 해시를 확인한 호출자가 raw를 전달합니다.
기존 FetchedDocument, DocumentStore, manual_sources 저장 계약은 변경하지 않았습니다.
원본 파일 참조를 임의로 열거나 PDF를 이 모듈로 파싱하지 않습니다.

raw_sha256은 수신 바이트 그대로의 해시(BOM 포함), text_sha256은 추출·정규화된
본문 text를 UTF-8로 인코딩한 해시입니다. 기존 수동 자료의 sha256에는 본문 텍스트 해시를
사용해야 하며 원본 바이트 해시를 대신 넣으면 안 됩니다.
향후 구절 위치는 text의 Python Unicode 문자 인덱스, 왼쪽 포함·오른쪽 제외 [start,end)입니다.
HTML 바이트·DOM 위치가 아닙니다. 제목은 본문 해시에 포함되지 않습니다.

결과는 검증되지 않은 자료입니다. 자료 ID·원본/텍스트 해시 연결과 사용자 확인은 호출자가
담당합니다. 미리보기는 HTML 실행 없이 일반 텍스트로 표시해야 합니다.
원문 속 지시문을 제거하거나 신뢰 판정하지 않으므로 AI에 연결할 때도 불신 데이터로 전달합니다.
본문 추출 성공은 사실 검증·승인·게시 허용을 의미하지 않습니다.
