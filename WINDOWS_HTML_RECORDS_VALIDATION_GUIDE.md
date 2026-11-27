# Windows에서 HTML 추출과 과거 AI 기록 통합 검증

기준 `main`은 `cf2025d94964e381a1d9729e42dce065ae7e49e5`다.
[PR #20](https://github.com/kojkdj06/ai-blog-automation/pull/20)의
`be8f509c0c8f36cf7bd0a2d4ff7424d83f6f74b8`와
[PR #21](https://github.com/kojkdj06/ai-blog-automation/pull/21)의
`d42f473491fa39d9433da070cb88686b9b4c1e65`를 이 순서로 결합했다.
통합 커밋 `80b05996e898ff4d42ebd83afbd423cb2fc848ce`는 Cloud 로컬 검증 브랜치에만 있다.
Windows에서 다시 결합하면 커밋 시각과 작성자가 달라질 수 있으므로 부모 커밋 순서와
파일 트리 SHA `d20b20f606a3dbd29b268287df750c1fdb04f823`로 동일성을 확인한다.

이 문서의 설치·브라우저·실제 서비스 절차는 Windows에서 아직 실행하지 않았다.
Google Desktop OAuth 준비와 오류 대응은 [기존 Blogger 실행 가이드](WINDOWS_BLOGGER_MVP_GUIDE.md)를 참고한다.

## 1. 기존 환경 보존 및 격리

- 기존 `E:\ai-blog-automation-live`와 그 아래 `.venv313`은 그대로 둔다.
- 기존 원장 `E:\ai-blog-automation\data\private\tavily_budget_2026-11.sqlite3`와 작업·복구 JSON, OAuth 설정을 복사하거나 덮어쓰지 않는다.
- 이 검증에는 사용자별 로컬 폴더와 별도 `.venv`를 쓴다. 공유·동기화 폴더, 심볼릭 링크, junction은 사용하지 않는다.
- 새 PowerShell 창을 사용한다. 아래 환경변수 설정은 그 프로세스와 자식 프로세스에만 적용한다.
- [사전 점검 스크립트](scripts/windows_integration_preflight.py)를 준비 작업 트리에서 별도 전달받아
  `$env:LOCALAPPDATA\AI-Blog-Windows-Checks\windows_integration_preflight.py`에 저장한다.
  이 파일은 검증 코드 체크아웃 밖에 둔다. 준비 브랜치나 검증 브랜치의 원격 공개를 전제로 하지 않는다.

## 2. 새 검증 폴더에 고정 커밋 재현

아래는 사용자 본인이 실행하는 쓰기 단계다. GitHub에서 코드를 내려받는다.
세 원격 참조 중 하나라도 이전과 다르면 멈추고 그 차이를 확인한다.

```powershell
$ErrorActionPreference = 'Stop'
$base = 'cf2025d94964e381a1d9729e42dce065ae7e49e5'
$html = 'be8f509c0c8f36cf7bd0a2d4ff7424d83f6f74b8'
$records = 'd42f473491fa39d9433da070cb88686b9b4c1e65'
$tree = 'd20b20f606a3dbd29b268287df750c1fdb04f823'
$repo = Join-Path $env:LOCALAPPDATA 'AI-Blog-Verify-HTML-Records'
if (Test-Path -LiteralPath $repo) { throw '검증 폴더가 이미 있습니다. 작업을 중단하세요.' }

function Invoke-CheckedGit {
    & git @args
    if ($LASTEXITCODE -ne 0) { throw 'Git 명령이 실패했습니다. 다음 단계로 진행하지 마세요.' }
}

Invoke-CheckedGit clone --no-checkout -c core.autocrlf=false https://github.com/kojkdj06/ai-blog-automation.git $repo
Set-Location -LiteralPath $repo
if ((Invoke-CheckedGit rev-parse refs/remotes/origin/main) -ne $base -or
    (Invoke-CheckedGit rev-parse refs/remotes/origin/feature/html-extraction-quality) -ne $html -or
    (Invoke-CheckedGit rev-parse refs/remotes/origin/feature/semantic-records-integration) -ne $records) {
    throw '원격 브랜치 SHA가 기준과 다릅니다.'
}
Invoke-CheckedGit switch -c verify/windows-html-records-local $base
Invoke-CheckedGit merge --ff-only $html
Invoke-CheckedGit -c 'user.name=Local Windows verification' -c 'user.email=local-verify@example.invalid' -c commit.gpgsign=false merge --no-ff -m 'Verify HTML extraction and historical review integration' $records
if ((Invoke-CheckedGit rev-parse 'HEAD^{tree}') -ne $tree) { throw '통합 파일 트리가 다릅니다.' }
Invoke-CheckedGit rev-list --parents -1 HEAD
Invoke-CheckedGit status --short --branch
```

출력에서 부모 순서가 `$html $records`인지 확인한다. 충돌이나 트리 불일치가 있으면
임의 해결·초기화하지 않는다. 위 브랜치는 이 체크아웃 로컬에서만 사용한다.

## 3. 독립 Python 환경 및 오프라인 사전 점검

64비트 Python 3.12.x를 사용한다. NumPy 2.5.4의 최소 버전은 Python 3.12이며,
`requirements-blogger.txt`가 기본 패키지 목록을 포함한다.
설치 명령은 패키지 저장소에 접근한다. Windows wheel 설치는 미검증이며 고정 버전 설치가
실패하면 버전과 오류를 기록하고 진행을 멈춘다.

```powershell
'PYTHONHOME', 'PYTHONPATH' | ForEach-Object {
    Remove-Item -LiteralPath "Env:$_" -ErrorAction SilentlyContinue
}
py -3.12 --version
if ($LASTEXITCODE -ne 0) { throw 'Python 3.12가 필요합니다.' }
py -3.12 -m venv .venv
if ($LASTEXITCODE -ne 0) { throw '가상환경 생성 실패' }
$python = Join-Path $repo '.venv\Scripts\python.exe'
& $python -I -B -m pip install -r .\requirements-blogger.txt
if ($LASTEXITCODE -ne 0) { throw '패키지 설치 실패' }

'TAVILY_API_KEY', 'OPENAI_API_KEY', 'GOOGLE_APPLICATION_CREDENTIALS' | ForEach-Object {
    Remove-Item -LiteralPath "Env:$_" -ErrorAction SilentlyContinue
}
$env:TAVILY_ENABLE_NETWORK = '0'
$env:TAVILY_LEDGER_PATH = Join-Path $repo 'data\private\tavily_budget_windows_integration.sqlite3'
$preflight = Join-Path $env:LOCALAPPDATA 'AI-Blog-Windows-Checks\windows_integration_preflight.py'
& $python -I -B $preflight
if ($LASTEXITCODE -ne 0) { throw '사전 점검 실패' }
& $python -B .\tests\run_offline.py test_html_extraction test_source_provenance test_semantic_record_integration test_blogger_ui test_search_to_blogger_draft
if ($LASTEXITCODE -ne 0) { throw '관련 오프라인 테스트 실패 또는 시간초과' }
```

사전 점검은 첫 실행용이다. 앱을 열기 전 `data`가 없거나 비어 있어야 하며,
지정한 경로의 링크·junction, Git 부모와 트리·작업 상태, 가상환경, 패키지 버전,
`pip check`, Streamlit CLI를 확인한다. 키는 존재 여부만 표시한다. OAuth JSON의
존재만 점검하려면 선택 인자 `--oauth-json`에 저장소와 기존 프로젝트 밖의 절대 경로를
줄 수 있다. 파일을 읽거나 경로·내용을 로그에 출력하지 않는다. OAuth 설정 유형·ACL과
실제 연결은 별도 확인 항목이다. 사전 점검 자체는 설치·복사·앱 실행을 하지 않는다.

## 4. Streamlit과 실사용 체크리스트

```powershell
& $python -B -m streamlit run .\app.py --server.address 127.0.0.1 --server.port 8502 --server.headless true --browser.gatherUsageStats false
```

같은 PC에서 `http://127.0.0.1:8502`를 연다. 기존 앱이 이 포트를 사용하면
기존 프로세스를 종료하지 말고 검증용 호스트의 포트와 브라우저 주소를 함께 바꾼다.

**실제 서비스 승인 전**

- [ ] Mock 검색과 예시 원고만으로 새 가상 작업을 저장하고, 불러온 뒤 자동 저장 후보와 복구 원본을 확인한다.
- [ ] 복구가 새 작업을 만들고 예전 파일과 스냅샷을 유지하는지 확인한다. 실제 AI·OAuth·전송 버튼과 외부 URL 수집은 실행하지 않는다.
- [ ] Blogger 미연결 상태와 초안 전송 차단을 확인한다. 가상 AI 기록과 Fake Blogger는 위 오프라인 테스트로 먼저 점검한다.

**사용자가 각 서비스 사용과 전송을 별도로 승인한 뒤**

- [ ] 공공데이터포털 `https://www.data.go.kr/data/15062804/fileData.do`의 실제 페이지를 수집한다. 브라우저 본문과 추출 미리보기에서 본문·공통 안내·경고를 비교하고, JavaScript 렌더링 내용이 누락되는지 적는다.
- [ ] 현재 검토 결과 확인 후 별도 버튼으로 AI 기록을 생성한다. 가상 작업에 저장하고 앱을 다시 열어 기록을 불러온다. 자동 저장 스냅샷에서 별도 작업으로 복구하고 원본과 기록을 비교한다.
- [ ] 원고 또는 등록 출처를 바꾸면 기록이 재검토 대상으로 표시되고 이전 승인이 해제되는지 확인한다. 열람이나 복구가 AI 동의 또는 Blogger 승인을 되살리지 않아야 한다.
- [ ] 테스트 계정과 저장소 밖의 별도 OAuth 설정으로 연결 해제·재연결을 확인한다. 기존 운영 블로그와 기존 인증 파일을 사용하지 않는다.
- [ ] 별도 테스트 블로그에서 사람 확인과 전송 승인을 다시 한 뒤 비공개 초안을 **한 건만** 보낸다. 관리자 화면에서 `DRAFT`와 초안 수를 확인하고, 같은 세션에서 중복 전송이 차단되는지 UI로 확인한다. 결과가 불확정이면 관리자 화면에서 먼저 확인하고 재전송하지 않는다.

실제 OpenAI와 Blogger 검증에는 사용자가 직접 준비한 별도 테스트 자격증명만 사용한다.
위 격리용 원장 경로를 계속 유지한다. 자동 공개 게시·예약 게시는 검증 범위 밖이다.

## 5. 종료 및 원래 환경 복귀

검증 Streamlit을 실행한 PowerShell에서 `Ctrl+C`를 누르고 브라우저 탭과 해당 셸을 닫는다.
기존 프로젝트는 별도 창에서 평소 실행 절차와 `.venv313`으로 다시 연다.
검증 폴더의 가상 파일과 보고서는 격리된 폴더에 보존한다. 기존 프로젝트나 원장에 복사하지 않는다.
