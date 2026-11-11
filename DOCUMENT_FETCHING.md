# v0.3-3A 원문 수집 준비

후속 v0.3-3B-1 구현은 HTTP_FETCHING.md를 참조하세요. 아래 내용은 3A 단계의 기록이며, 현재 실제 수집기는 명시적 enabled=True일 때만 선택 가능합니다.

## 구현과 사용 경계

- document_fetcher.py: FetchedDocument, DocumentFetcher, MockDocumentFetcher, get_document_fetcher().
- fetch_policy.py: 네트워크 없이 URL/목적지/리디렉션/응답 정책 검사.
- 기존 app.py, SearchResult, 검색·승인·저장·Mock 검증 경로는 수정하지 않았습니다. UI에 원문 수집 버튼을 추가하지 않았습니다.
- 기존 JSON 스키마에 원문 자료를 삽입하지 않습니다. 새 자료형은 독립적으로 to_dict()/from_dict() 직렬화를 지원합니다.
- get_document_fetcher()의 기본값은 Mock입니다. real 등 미연결 모드는 오류이며, Mock 대체나 네트워크 호출이 없습니다.

```python
from document_fetcher import get_document_fetcher
from research import get_search_provider

source = get_search_provider().search('가상 주제', '최신 공식 자료')[0]
document = get_document_fetcher().fetch(source)
assert document.method == 'mock'
assert document.access_status == 'mock_fetched'
```

## FetchedDocument

source_id, original_url, final_url, http_status, content_type, collected_at,
access_status, content_base64, sha256, error_type, error_reason, method.

- 내용은 원래 바이트를 그대로 Base64로 저장합니다. SHA-256은 Base64 문자열이 아니라 원래 바이트의 해시입니다. content_bytes()로 복원합니다.
- HTML을 실행·렌더링하거나 PDF 텍스트를 추출하지 않습니다. PDF Mock은 형식 구분 테스트용 바이트이며 실제 PDF 파서 검증을 대신하지 않습니다.
- 별도 원문 파일 저장 위치는 이번 단계에서 지원하지 않습니다.
- 미확인 값은 null입니다. Mock의 collected_at은 가상 수집 실행 시각입니다. 실제 HTTP 상태/최종 URL을 추정하지 않습니다. fixture로 지정한 HTTP 상태는 Mock 상황일 뿐입니다.
- mock_fetched는 실제 수집·사실 검증 완료가 아닙니다. 실패·차단에는 내용과 해시를 넣지 않습니다.
- SearchResult를 변경하지 않고 검색 요약·raw_content를 원문에 복사하지 않습니다. fixture가 없으면 실패합니다.

## 오프라인 검사 범위

- 인증 정보 없는 HTTP(S), 기본 웹 포트만 허용. 공백·제어 문자·역슬래시·비정규 IP 호스트 차단.
- 로컬 이름, 사설/루프백/링크 로컬/공유/특수 IP, 메타데이터 주소, 일부 IPv6 전환 대역 차단.
- validate_url()은 구문 검사이며 접속 승인 함수가 아닙니다.
- authorize_destination(url, resolved_ips)는 전체 DNS 주소 중 하나라도 비공개이면 거부합니다. DNS 결과가 없으면 거부합니다. 실제 DNS 조회는 구현하지 않았습니다.
- FetchPolicy.redirect()는 상대 주소를 해석한 뒤 각 목적지를 재검사합니다. 실제 HTTP 자동 리디렉션은 없습니다.
- 기본 최대 3회 리디렉션, 2MiB, 10초. Mock 응답 바이트 수·모의 경과 시간으로 검증합니다.
- Content-Type과 선두 시그니처로 HTML/PDF를 구분합니다. 완전한 형식 파싱·악성 문서 검사 기능이 아닙니다.

## 실제 수집기 연결 전 필수 작업 (v0.3-3B)

1. DNS 응답을 목적지 호스트에 결합하고 허용한 IP로 연결을 고정하여 DNS 재바인딩을 막습니다. 연결된 실제 피어 IP도 확인해야 합니다.
2. 자동 리디렉션을 끄고 모든 hop에서 DNS/URL 검사를 반복합니다. DNS·TLS·읽기를 포함한 전체 시간 예산과 횟수 제한을 적용합니다.
3. Content-Length만 신뢰하지 말고 스트리밍 읽기 중 한도를 적용합니다. 압축 해제 후 크기에도 한도를 적용해야 합니다.
4. 인증 헤더·쿠키·프록시 자격증명을 전달하지 않는 독립 수집 클라이언트를 사용합니다.
5. 원문 저장 시 프로젝트 전용 디렉터리, 안전한 파일명과 원자적 기록 정책을 마련합니다. 콘텐츠는 실행하지 않습니다.
6. 실패·차단·일부 다운로드를 성공으로 기록하지 않는 오류 처리를 검증합니다.
7. 실제 다운로드는 별도 승인 이후에만 시험합니다. 원문을 확보했다는 사실과 주장 검증은 별도입니다.

## 테스트

`.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v`

기존 47개 + 신규 15개 = 62개. 기존 사용자 JSON과 운영 Tavily 원장은 테스트 전후 바이트 해시로 비교합니다. 실제 DNS/HTTP 요청과 Tavily 추가 요청은 수행하지 않습니다.
