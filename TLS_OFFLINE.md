# v0.3-3B-2E 오프라인 TLS 신뢰 진단

## 실행 범위

`tls_offline.py`는 URL/연결 활성화 옵션이 없는 로컬 전용 모듈입니다. 기존 http_transport.py, http_fetcher.py, fetch_once.py의 실제 연결 흐름에는 아직 연결하지 않았습니다.

```powershell
Set-Location 'E:\ai-blog-automation'
.\.venv\Scripts\python.exe -B .\tls_offline.py
```

현재 사용자 Windows CA/ROOT와 Python 기본 SSLContext의 열거 가능한 CA를 읽기 전용 비교합니다. 인증서 설치·삭제·신뢰 변경·네트워크 요청을 수행하지 않습니다. API 키를 읽지 않습니다. SSLKEYLOGFILE이 설정되어 있으면 context 생성에 따른 파일 생성을 피하기 위해 진단을 차단합니다.

## 내부 처리와 출력 경계

- ssl.enum_certificates()로 메모리에서 열거하고 서버 인증 목적을 필터링합니다.
- ssl.create_default_context()의 CERT_REQUIRED와 check_hostname을 확인합니다. 설정을 완화하거나 다른 CA를 주입하지 않습니다.
- Python get_ca_certs(binary_form=True)는 CA 열거 범위입니다. Windows의 목적 필터 통과 전체 인증서와 같은 범위라고 간주하지 않습니다.
- DER과 이름 인코딩은 메모리에서만 취급합니다. Windows Crypt32의 CertCreateCertificateContext/CertFreeCertificateContext로 파싱하며 저장소 변경 또는 자동 체인 검색 API는 사용하지 않습니다.
- 인증서 지문·Subject·Issuer 키는 메모리 비교용이며 출력하지 않습니다. 내부 자료 객체의 repr에도 포함하지 않습니다. 인증서 원문 파일은 만들지 않습니다.
- 공개 출력은 개수·중복 제거 후 교집합 크기·후보 존재 여부·고정 오류 코드뿐입니다. 원본 예외·인증서·개인정보·비밀 값은 내보내지 않습니다.

## 주어진 TLS 객체의 체인 조회

inspect_tls_object(tls_object, snapshot)은 이미 존재하는 TLS 객체만 받습니다. connect/do_handshake/send/recv/read/unwrap를 호출하지 않습니다. get_unverified_chain()만 한 번 호출하고 성공·실패 모두 close()를 시도합니다. 객체의 소유권을 넘기는 API입니다.

실패한 핸드셰이크 뒤 체인 조회가 가능하다는 보장은 없습니다. 빈 체인/예외/파싱 실패이면 chain_unavailable로 종료하며 재시도나 검증 우회는 없습니다. close 실패는 cleanup_failed로 구분합니다.

## 후보 분석의 의미

- 서버 제시 인증서 목록과 로컬 발급자 이름 후보를 비교합니다.
- 신뢰 앵커 후보는 Python CA 집합에 정확히 같은 DER이 존재하는 경우만 인정합니다.
- 이름 키의 경로와 DER 동일성은 서명·유효기간·EKU·Basic Constraints·폐지 여부 검증을 대신하지 않습니다.
- 루트가 서버 체인에 없다는 사실만으로 누락이라고 판정하지 않습니다.
- self_issued는 이름 일치일 뿐 self_signed 검증 완료가 아닙니다.
- 이름 인코딩이 다르면 같은 발급자라도 후보가 누락될 수 있습니다. 이름이 같아도 서로 다른 키일 수 있습니다.
- fact_verification_status는 항상 insufficient입니다. verified 상태를 생성하지 않습니다.
- 인증서 최대 32개, 1개 128KiB, 전체 2MiB와 후보 경로 깊이/연산 제한이 있습니다. 경로 연산 한도 초과의 후보 여부는 null입니다.

## 실제 확인 결과 (2026-11-07)

Windows 사용자 계정: Windows 서버 인증 목적 항목 120개(중복 제거 119), Python 열거 CA 111개, 정확한 DER 교집합 111개. Python에만 있는 CA 0개, Windows 집합에만 있는 항목 8개. context 로딩 경고 0개.

제한된 Codex 실행 계정에서는 Windows 고유 항목 91개, Python CA 83개, 교집합 83개였습니다. 실행 계정에 따라 관측 집합이 다르므로 실제 시험 계정을 고정해야 합니다.

이 차이만으로 CA 8개가 누락됐다고 판단하지 않습니다. 실제 example.com 체인은 조회하지 않았으므로 코드 20의 원인은 아직 확정할 수 없습니다.

## 테스트

`.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v`

기존 123개 + 신규 21개 = 144개 통과. 가짜 저장소·체인·TLS 객체로 신뢰 목적 필터, 원문 비노출, 중간/루트 후보 차이, 순환 경로, 조회 실패, 안전하지 않은 context 거부, 객체 정리를 확인했습니다. 전체 테스트에서 외부 DNS/HTTP 연결을 차단하고 운영 data/ 파일의 전후 해시를 비교했습니다.

## 미구현/별도 승인 범위

- 실제 example.com의 TCP/TLS 연결 및 실패 지점에서 체인을 캡처하는 통합 코드
- 완전한 X.509 서명·정책 검증 또는 Windows CryptoAPI와 OpenSSL의 동일 체인 검증 비교
- 인증서 설치·설정 변경 또는 자동 복구

현재 단계는 위 기능을 실행하거나 구현한 것으로 주장하지 않습니다. 실제 연결은 별도 승인 이후에만 진행합니다.
