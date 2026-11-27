# v0.3-3B-1 실제 HTTP 원문 수집기 (오프라인 검증)

## 이번 단계

실제 DNS·HTTP·Tavily·AI 요청은 수행하지 않았습니다. Mock이 기본값이며 UI에는 실제 수집 버튼을 연결하지 않았습니다. 운영 원장·키·사용자 JSON은 변경하지 않았습니다.

추가: http_transport.py, http_fetcher.py, tests/test_v033b1.py.
수정: document_fetcher.py (명시적 실제 수집 factory, storage_path 선택 필드).

## 명시적 활성화

- get_document_fetcher()는 계속 Mock입니다.
- get_document_fetcher('real')는 차단합니다.
- get_document_fetcher('real', enabled=True)로만 실제 수집기를 만들 수 있습니다.
- HTTPDocumentFetcher()와 PinnedHTTPTransport()는 기본 비활성입니다. 별도 전역 환경변수는 활성화하지 않았습니다.
- 테스트에서는 enabled=True여도 가짜 resolver/transport/시계/소켓만 사용합니다. 이를 실제 외부 수집 성공으로 해석하지 않습니다.

## 구현

1. 전체 DNS 결과를 검사하고 첫 번째 허용 숫자 IP 하나로만 연결합니다. 다른 IP로 자동 재시도하지 않습니다.
2. OS DNS 조회는 종료 가능한 별도 프로세스에서 수행하도록 구현했습니다. 남은 시간 내 응답이 없으면 프로세스를 종료합니다. 테스트에서는 이 프로세스도 가짜 객체입니다.
3. 소켓 connect에는 숫자 IP만 전달합니다. DNS를 다시 조회하는 create_connection은 사용하지 않습니다. TCP/TLS 연결 뒤 실제 peer IP를 재확인합니다.
4. HTTPS는 ssl.create_default_context()의 CA·hostname 검증을 유지합니다. URL 원래 호스트를 SNI와 Host 헤더에 사용합니다.
5. 프록시 환경변수·브라우저 쿠키·인증 헤더·Tavily 키를 전달하지 않습니다. HTTP/1.1 GET만 사용합니다.
6. 자동 리디렉션은 없으며 모든 hop마다 URL·DNS·peer를 검사합니다. 최대 3회입니다.
7. 기본 전체 10초, 연결/TLS 5초, 읽기 5초입니다. 각 단계는 남은 전체 시간 이하로 제한됩니다. watchdog이 활성 소켓을 닫아 헤더 수신 중에도 전체 네트워크 기한을 제한합니다.
8. 전송 및 압축 해제 후 크기를 각각 2MiB로 제한합니다. Content-Length가 없어도 스트리밍 중 검사합니다. gzip/identity만 지원하고, 다중 gzip/추가 바이트·불완전 gzip은 실패시킵니다.
9. 중복/모호한 framing, 일부 응답(206/Content-Range), HTTP 200 이외 상태는 실패로 처리합니다. HTML/PDF MIME 및 시그니처를 검사합니다.
10. 검증 완료 바이트만 data/private/documents/에 UUID .bin 파일로 저장합니다. 임시 기록→flush/fsync→원자적 hard link 공개 방식이며 덮어쓰지 않습니다. hard link를 지원하지 않는 파일 시스템은 안전하게 실패합니다.
11. FetchedDocument.storage_path에 보관 위치를 기록합니다. 기존 content_base64와 해시도 유지하며 검색 요약·원문·사실 검증은 구분합니다. 문서를 실행하거나 PDF 텍스트를 추출하지 않습니다.

## 테스트 범위와 한계

- DNS 재바인딩/내부 IP, TLS 실패, 리디렉션 우회, 압축 폭탄, 중간 다운로드 중단, 연결/읽기/전체 기한, 저장 오류/충돌/정리를 가짜 입력으로 검증합니다.
- 실제 운영체제 DNS 자식 프로세스의 시작·종료 및 CA/서버 TLS 상호작용은 실제 네트워크에서 검증하지 않았습니다.
- 디스크 fsync/link 같은 OS 저장 호출을 실행 중 강제 중단하는 기능은 없습니다. 저장 반환 뒤 전체 시간 초과를 발견하면 완성 파일도 제거하고 실패로 처리합니다. DNS 자식 프로세스 정리에는 최대 추가 1초의 join 대기가 있습니다. 이를 완전한 벽시계 종료 보장으로 주장하지 않습니다.
- 저장 경로의 symlink/junction을 검사하지만 악의적인 로컬 사용자가 저장 디렉터리를 동시에 교체하는 공격까지 완전히 차단하지 못합니다. 실제 운용 전 해당 디렉터리 ACL을 신뢰된 실행 사용자로 제한해야 합니다.
- .bin은 실행하지 않으며 HTML/PDF 완전한 파싱·악성 코드 검사·샌드박싱은 미구현입니다.
- 앱 UI, 사용자 JSON의 원문 목록 연결, 원문 기반 사실 검증은 구현하지 않았습니다. 이번 단계는 독립 수집기입니다.

## 실제 웹페이지 1건 시험 전

1. 대상 URL·최대 요청/리디렉션 수·시간/크기 제한과 저장 위치에 대해 별도 승인을 받습니다.
2. 기본 비활성 상태, 원장 무변경, 비밀 헤더 미전달을 재확인합니다.
3. Python 자식 프로세스가 안전하게 시작되는 실행 진입점(if __name__ == '__main__')을 준비합니다. Streamlit에는 아직 연결하지 않습니다.
4. OS CA 저장소 및 저장 폴더의 ACL/NTFS hard link 지원을 확인합니다. 실패 시 인증 검증이나 원자적 저장을 우회하지 않습니다.
5. 자동 재시도 없이 실행하고 전체 리디렉션 횟수·최종 URL·IP·크기·해시·오류·파일 정리를 확인합니다. 성공해도 사실 검증 완료는 아닙니다.
6. 실제 시험 이후 실행 객체를 비활성화합니다. Tavily/AI 호출은 별도 범위입니다.
