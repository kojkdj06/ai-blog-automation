# v0.3-3B-2F TLS 연결 진단 준비

이번 단계에서는 실제 DNS/TCP/TLS/HTTP 연결을 수행하지 않았습니다. tls_probe.py와 가짜 객체 테스트만 추가합니다. 기존 다운로드 코드·사용자 JSON·Tavily 원장·API 설정은 변경하지 않습니다.

## 기본 실행 — 네트워크 없음

```powershell
Set-Location 'E:\ai-blog-automation'
.\.venv\Scripts\python.exe -B .\tls_probe.py
```

status=disabled, dns_attempts=0, connection_attempts=0입니다. 로컬 인증서 열거도 실행하지 않습니다.

## 별도 승인 후에만 사용할 형식 — 이번에는 실행하지 않음

```text
python -B tls_probe.py --execute --approve-tls-connect
```

두 옵션이 모두 필요합니다. 승인 옵션은 사용자 의사 표시를 확인하는 인터페이스이며 대화 승인 내용을 자동 검증하는 암호학적 토큰은 아닙니다. 실제 실행은 별도 승인 범위입니다.

## 연결 범위

- 대상은 example.com:443 고정. 다른 호스트·URL·포트 입력 옵션이 없습니다.
- 로컬 CA 비교 → 안전한 기본 SSLContext 확인 → DNS 한 번 → 전체 주소 검사 → 첫 허용 숫자 IP 한 개 → TCP connect 최대 한 번 → TLS handshake 한 번 순서입니다.
- 자동 재시도·다른 IP 대체·리디렉션·HTTP 요청·원문 다운로드·AIA/OCSP/CRL 조회는 없습니다.
- socket.connect에는 숫자 IP만 전달하고 TLS 전후 peer IP를 다시 검사합니다. IP 값은 출력하지 않습니다.
- SNI/hostname은 example.com, CERT_REQUIRED와 check_hostname은 필수입니다. 신뢰 설정이나 인증서를 수정하지 않습니다.
- SSLKEYLOGFILE이 있으면 파일 생성을 피하기 위해 context 생성 전 차단합니다.
- 기본 전체 10초, TCP 5초, handshake 5초입니다. 각 timeout은 남은 전체 시간 이내입니다. watchdog은 활성 소켓을 닫습니다.
- OS 로컬 인증서 열거·파싱을 실행 중 강제로 중단하지는 않습니다. 반환 후 deadline을 확인하며 초과 시 연결하지 않습니다. DNS 프로세스 정리 대기에는 최대 추가 1초가 있을 수 있습니다.

## 체인 분석

핸드셰이크 성공 또는 SSL 검증 실패 후, 시간이 남고 소켓이 존재할 때만 tls_offline.inspect_tls_object()를 한 번 호출합니다. 검증을 끄고 다시 연결하지 않습니다. 조회 실패/빈 체인은 chain_unavailable로 종료합니다. 성공해도 후보 이름 그래프이지 사실 검증 완료가 아닙니다.

이 모듈은 예외 전체·verify_message·인증서 원문·이름·지문·API 키·인증 헤더를 출력/저장하지 않습니다. 출력에는 고정 오류 범주, 숫자 검증 코드, 개수와 후보 존재 여부만 포함합니다.

## 출력 항목

- status / host / port
- dns_attempts / connection_attempts / http_requests (항상 0)
- handshake_succeeded / peer_ip_verified
- failure_stage / error_type / tls_verify_code / tls_error_category
- local_trust_counts (허용 목록에 속한 숫자 개수만)
- chain_status / chain_analysis (인증서 개수·발급자 후보·신뢰 앵커 이름 경로 후보)
- cleanup_complete / probe_disabled_after / limits

handshake_failed와 chain_unavailable을 구분하며 체인을 조회하지 못했어도 기존 verify_code는 남깁니다. chain_analysis의 network_performed=False는 분석 함수 자체가 연결하지 않았다는 뜻입니다. 실제 연결 시도 여부는 최상위 dns_attempts/connection_attempts를 기준으로 확인합니다.

프로세스 안의 객체는 한 번만 사용 가능합니다. run 종료 시 enabled/approved를 해제하고 소켓과 timer를 정리합니다. 실패 후에도 자동 재시도하지 않습니다. CLI 프로세스를 다시 실행하는 것은 별도의 사용자 승인 대상입니다.

## 테스트 및 제한

가짜 DNS·소켓·SSLContext·TLS·timer로 인증서 실패 후 체인 조회, 조회 실패, timeout, peer 불일치, 재사용 차단, SNI 유지, 무승인 차단, 원문 비노출, 정리를 확인합니다. 실제 핸드셰이크 실패 뒤 Python이 체인을 반환할지는 아직 미확인입니다.

실제 네트워크 진단은 사용자 승인 후 Windows 사용자 PowerShell에서 별도로 수행해야 합니다. 기존 코드 20의 원인은 아직 확정되지 않았으며, 진단 준비 완료를 인증서 문제 해결로 해석하지 않습니다.
