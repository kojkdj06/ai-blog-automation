# Windows 통합 검증 기준

검증할 애플리케이션은 `fix/p2-usability`의
`796ff66bf4774e4f79eb70a47b93faa445c5bc7f`이며 트리는
`7b22bae7fcc05f01d3bc4989516b59fe1c9f61f7`이다.
전달 브랜치 `verify/windows-validation-baseline`은 이 커밋에 준비 문서와 기존 점검 스크립트만 추가한다.
전달 커밋과 트리 SHA는 함께 제공하는 검증 결과와 대조한다.

## 포함 관계

| 기준 | 커밋 | 관계 |
|---|---|---|
| 기준 main | `cf2025d94964e381a1d9729e42dce065ae7e49e5` | 통합의 공통 기준 |
| PR #20 | `be8f509c0c8f36cf7bd0a2d4ff7424d83f6f74b8` | HTML 본문 우선 추출·품질 경고 및 v1/v2 출처 기록 호환 |
| PR #21 | `d42f473491fa39d9433da070cb88686b9b4c1e65` | 과거 AI 검토 기록 생성·저장·복구 |
| 최초 통합 | `80b05996e898ff4d42ebd83afbd423cb2fc848ce` | 부모 순서 #20 → #21, 트리 `d20b20f606a3dbd29b268287df750c1fdb04f823` |
| P0 | `de8ccd8386ccd8f427bc893ac0b719da9ed06b62` | 정확한 전송 요청에 동의 연결·동의 소비·자동 재시도 차단 |
| P1 | `60c5310dc0f7fe080355b57d06102a673119c98b` | 오류·승인 초기화·저장 결과 불확정 안내 |
| P2 | `796ff66bf4774e4f79eb70a47b93faa445c5bc7f` | 5단계·수집 품질·AI 검토 상태 문구 |

P2의 첫 번째 부모 이력은 P1 → P0 → 최초 통합 순이다. PR #14의
`semantic_records.py`와 `tests/test_semantic_records.py`는 PR #21과 동일한 Git blob이다.
PR #14 전체 커밋 이력의 병합을 전제로 하지 않는다.

문서 준비 이력은 최초 통합에서 갈라져 `0560c22b832bf464a8bba7fc8305b07590bd477f`
(가이드와 점검 스크립트) → `1cebf2139fa657ef248382acd3140141d691391f`
(시나리오와 오류 정책) → `54996ea36574d62f4956e741f763bbf94497c1ca`
(UX 검토) 순서다. 전달 브랜치에 다섯 파일을 원본 그대로 가져왔다.

- [실행 가이드](WINDOWS_HTML_RECORDS_VALIDATION_GUIDE.md)
- [Windows 시나리오](WINDOWS_INTEGRATION_TEST_SCENARIOS.md)
- [오류 대응 정책](WINDOWS_ERROR_RECOVERY_POLICY.md)
- [UX 검토](UX_ERROR_MESSAGE_REVIEW.md)
- [최초 통합용 점검 스크립트](scripts/windows_integration_preflight.py)

기존 가이드의 Git 재결합 절차와 점검 스크립트는 최초 통합 트리에 고정되어 있다.
아래 절차를 사용한다. UX 검토 문서의 기존 문제 설명은 당시 상태이며 P0–P2 변경 이력과 함께 읽는다.

## 새 Windows 폴더에서 재현

Cloud에서 만든 전체 Git bundle을 승인된 파일 전달 경로로 Windows에 복사한다.
bundle에는 대상 브랜치의 커밋 이력이 들어가므로 저장소 접근 권한이 있는 사용자에게만 전달한다.
Windows에서는 GitHub 연결과 원격 푸시 없이 아래 명령으로 체크아웃할 수 있다.

```powershell
$ErrorActionPreference = 'Stop'
function Invoke-CheckedGit {
    & git @args
    if ($LASTEXITCODE -ne 0) { throw 'Git 검증 또는 체크아웃 실패' }
}
$bundle = Read-Host '전달받은 .bundle 파일의 절대 경로'
$expectedHead = Read-Host '검증 결과에 보고된 전달 커밋 SHA'
$expectedTree = Read-Host '검증 결과에 보고된 전달 트리 SHA'
$branch = 'verify/windows-validation-baseline'
$code = '796ff66bf4774e4f79eb70a47b93faa445c5bc7f'
$repo = Join-Path $env:LOCALAPPDATA 'AI-Blog-Verify-Final-Baseline'
if (Test-Path -LiteralPath $repo) { throw '검증 폴더가 이미 있습니다.' }

Invoke-CheckedGit clone --branch $branch --single-branch -c core.autocrlf=false -- $bundle $repo
Set-Location -LiteralPath $repo
if ((Invoke-CheckedGit rev-parse HEAD) -ne $expectedHead -or
    (Invoke-CheckedGit rev-parse 'HEAD^{tree}') -ne $expectedTree -or
    (Invoke-CheckedGit rev-parse 'HEAD^') -ne $code -or
    (Invoke-CheckedGit rev-parse "${code}^{tree}") -ne '7b22bae7fcc05f01d3bc4989516b59fe1c9f61f7' -or
    (Invoke-CheckedGit status --porcelain)) { throw '기준 SHA, 트리 또는 작업 상태가 다릅니다.' }
Invoke-CheckedGit diff --name-status $code HEAD
```

마지막 출력은 위 다섯 준비 파일과 이 문서, 총 여섯 개의 추가여야 한다.
폴더와 상위 경로가 로컬 드라이브에 있고 링크·junction·동기화 폴더가 아닌지 확인한다.

## Windows 실행과 데이터 보호

기존 `E:\ai-blog-automation-live`, `.venv313`, 작업·복구 파일, OAuth 설정,
`E:\ai-blog-automation\data\private\tavily_budget_2026-11.sqlite3`는 그대로 둔다.
새 검증 폴더에서 `data`가 없거나 비어 있는 상태로 시작하며 가상 자료만 쓴다.
새 PowerShell 창에서 다음 명령을 사용한다. 패키지 설치에는 패키지 저장소 접근이
필요할 수 있다. 오프라인 환경이면 동일한 고정 버전의 Windows wheel을 별도로 준비한다.

```powershell
'PYTHONHOME', 'PYTHONPATH', 'OPENAI_API_KEY', 'TAVILY_API_KEY', 'GOOGLE_APPLICATION_CREDENTIALS' |
    ForEach-Object { Remove-Item -LiteralPath "Env:$_" -ErrorAction SilentlyContinue }
$env:TAVILY_ENABLE_NETWORK = '0'
$env:TAVILY_LEDGER_PATH = Join-Path $repo 'data\private\tavily_budget_windows_integration.sqlite3'
if ((Test-Path .\data) -and (Get-ChildItem -LiteralPath .\data -Force)) { throw '검증 데이터 폴더가 비어 있지 않습니다.' }
py -3.12 -c 'import struct; raise SystemExit(0 if struct.calcsize("P")==8 else 1)'
if ($LASTEXITCODE -ne 0) { throw '64비트 Python 3.12가 필요합니다.' }
py -3.12 -m venv .venv
if ($LASTEXITCODE -ne 0) { throw '가상환경 생성 실패' }
$python = Join-Path $repo '.venv\Scripts\python.exe'
& $python -I -B -m pip install -r .\requirements-blogger.txt
if ($LASTEXITCODE -ne 0) { throw '패키지 설치 실패' }
& $python -I -B -m pip check
if ($LASTEXITCODE -ne 0) { throw '의존성 검사 실패' }
& $python -I -B -m streamlit version
if ($LASTEXITCODE -ne 0) { throw 'Streamlit 검사 실패' }
& $python -B .\tests\run_offline.py test_html_extraction test_source_provenance test_semantic_record_integration test_generation_screen test_blogger_ui test_search_to_blogger_draft
if ($LASTEXITCODE -ne 0) { throw '오프라인 테스트 실패 또는 시간초과' }
& $python -B -m streamlit run .\app.py --server.address 127.0.0.1 --server.port 8502 --server.headless true --browser.gatherUsageStats false
```

의존성은 최초 통합과 P2 사이에 변경되지 않았다. 비밀키 값이나 OAuth JSON 내용을
출력하지 않는다. Mock 검색·예시 원고·가상 저장과 복구를 먼저 확인한다.

## 이전 파일과 실패 대응

- 기록 필드가 없는 구버전 파일은 기록 없는 작업으로 취급한다. 기록이 포함된 파일을
  구버전 앱에서 다시 저장하면 기록 필드가 유실될 수 있으므로 원본 대신 복사본으로 검증한다.
- 과거 기록은 원고·등록 자료 버전 일치 여부를 표시한다. 일치하더라도 현재 사실 검증이나 승인으로
  사용할 수 없으며, 복구 시 AI 동의·재요청 권한·Blogger 승인은 되살아나지 않는다.
- 손상, 중복 키, 미지원 버전 또는 크기 제한 오류가 발생하면 해당 파일을 보존한다.
  자동 변환하거나 해시를 다시 만들어 검증을 통과시키지 않는다.
- 저장 결과가 불확정이면 재저장 전에 대상 파일과 기존 작업 연결을 확인한다.
  복구가 중단되면 저장·전송을 진행하지 않고 기존 수동 파일과 원본 스냅샷을 보존한다.
- Git·설치·테스트 오류는 SHA와 실패 지점을 기록하고 중단한다. 원인 확인 전
  강제 초기화하거나 검증 파일을 기존 프로젝트에 복사하지 않는다.
- 종료는 검증용 Streamlit 셸에서 Ctrl+C로 한다. 기존 프로젝트는 원래 폴더와 가상환경에서 별도로 실행한다.

## 검증 기록과 실사용 승인

| 코드 기준 | 기존 관련 테스트 | 기존 전체 회귀 |
|---|---:|---:|
| 최초 통합 | 148 | 641 |
| P0 | 87 | 645 |
| P1 | 117 | 648 |
| P2 | 111 | 648 |

위 숫자는 이전 Linux 오프라인 실행의 통과 기록이다. 최종 준비 작업은 코드 트리
비교와 bundle 복제 검사로 확인하며 전체 회귀를 다시 실행하지 않는다.

Windows의 패키지 설치, 한글 경로·파일 잠금, 브라우저 배치, 공공데이터 페이지의 동적
본문, 저장·복구와 승인 초기화는 이 통합 기준에서 실사용 미검증이다.
실제 URL·Tavily·OpenAI·Google OAuth·Blogger 사용은 각 서비스별 사용자 승인 후
별도 테스트 자격증명과 가상 자료로 진행한다. OpenAI 전송 내용·모델·과금 가능성을 확인하고,
Blogger는 대상 테스트 블로그와 최종 원고를 다시 확인해 비공개 초안 한 건만 전송한다.
처리 결과가 불확정이면 자동 재요청하지 않는다. Blogger 관리자 화면이나 서비스 사용 기록으로 먼저 확인한다.
