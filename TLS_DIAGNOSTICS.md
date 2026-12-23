# TLS 오류 진단 (v0.3-3B-2C)

기존 인증서 검증·SNI·호스트명 검증·예산·저장 위치 정책은 유지합니다. 실제 DNS/HTTP/Tavily 요청을 재시도하지 않았습니다.

## 추가 필드

FetchedDocument와 fetch_once.py 출력에 다음 선택 필드를 추가합니다. 기존 자료에 필드가 없으면 null로 처리합니다.

- failure_stage: dns / tcp_connect / tls_handshake / http_headers / http_body / file_storage
- tls_verify_code: SSLCertVerificationError의 음수가 아닌 정수 verify_code. 없거나 자료형이 잘못되면 null.
- tls_error_category: 정규화된 고정 범주. 원본 verify_message/예외 문자열/인증서 데이터는 기록하지 않습니다.

## 호환성 및 분류

- 인증서 검증 실패는 기존 error_type=tls_validation_failed를 유지합니다.
- 일반 SSLError는 tls_protocol_error로 구분합니다. 이것만으로 실제 TLS 버전 오류라고 단정하지 않습니다. 암호화 연결의 다른 SSL 오류도 포함합니다.
- TimeoutError 또는 전체 제한 만료가 확인되면 error_type=timeout을 우선합니다. 함께 발생한 TLS 코드/범주는 부가 진단으로 남을 수 있습니다.
- 기존 error_reason은 고정된 안전한 안내 문구입니다. 원본 오류의 임의 텍스트는 전달하지 않습니다.

## 검증 코드 범주

2/20/21: untrusted_chain
18/19: self_signed
9: not_yet_valid
10: expired
23: revoked
62/64: hostname_mismatch
그 밖 또는 미확인: other_certificate_error
일반 SSL 오류: protocol_error (검증 코드 null)

범주는 OpenSSL 코드의 요약이며 CA 설치·TLS 설정 변경을 자동 결정하지 않습니다. 새로운 코드에 대해 원본 메시지로 추측하지 않습니다.

## 실패 단계

전송 계층은 원래 예외 유형을 유지하면서 고정 fetch_stage 속성만 내부 전달합니다. TCP 연결, TLS context/handshake, HTTP 요청 전송/헤더 수신을 구분합니다. 수집 계층은 DNS, 본문, 저장 단계를 기록합니다. Fake 전송이 단계 속성 없이 SSL 예외를 전달하면 연결 단계의 SSL 오류를 tls_handshake로 해석합니다.

SSL context 생성 실패도 tls_handshake 단계에 포함합니다. http_headers는 요청 전송을 포함하며, 서버 응답 헤더만을 뜻하지는 않습니다.

## 보안과 제한

- CERT_REQUIRED와 check_hostname, URL hostname의 SNI를 유지합니다. 검증 우회나 CA 변경은 하지 않습니다.
- 실패 시 원문/해시/저장 경로는 반환하지 않습니다. 임시 파일 정리 및 CLI 객체 비활성화를 회귀 테스트합니다.
- 과거 실제 실패의 verify_code는 복구할 수 없습니다. 이 변경으로 과거 원인을 확정한 것은 아닙니다.
- 실제 재시험은 별도 승인 범위입니다. 진단을 위해 인증서 전체, 인증 헤더, API 키, 원본 traceback을 공유하지 마세요.

## 오프라인 테스트

.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v

체인/호스트명/일반 SSL/시간 초과/헤더/본문/저장 실패, 소켓과 파일 정리, 구형 자료, CLI 진단 전달 및 비활성화를 가짜 객체로 검증합니다.
