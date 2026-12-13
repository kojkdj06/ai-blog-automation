# 하루 1편 자동 초안: 주 1회 자동 실행 허용(대화형).
# 사람이 Gemini 무료 등급·결제 미연결, Tavily 무료 요금제·결제 수단 없음을 직접 확인하고, 앞으로 7일 동안
# 자동 실행을 허용한다는 기록(permit.json)을 %LOCALAPPDATA%\AIBlogAutomation\auto-daily-v1 에 남긴다.
# 기록에는 시각과 키의 SHA-256만 들어간다(키 자체는 넣지 않음). 키는 기존 실행 파일이 DPAPI로 저장한 것을 읽기만 한다.
# 외부 호출은 하지 않는다.
$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    Write-Host '%LOCALAPPDATA%를 찾을 수 없습니다.'
    exit 1
}
$base = Join-Path $env:LOCALAPPDATA 'AIBlogAutomation'
$geminiFile = Join-Path $base 'gemini-free-v1\gemini-key.dpapi'
$tavilyFile = Join-Path $base 'tavily-free-v1\tavily-key.dpapi'
$autoDir = Join-Path $base 'auto-daily-v1'
$permitFile = Join-Path $autoDir 'permit.json'

function Get-KeySha($file) {
    # DPAPI로 저장된 키를 풀어 SHA-256만 돌려준다. 실패하면 $null(오류 내용은 출력하지 않음).
    try {
        $secure = ConvertTo-SecureString -String ((Get-Content -LiteralPath $file -Raw -Encoding ASCII).Trim())
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        try { $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
        finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
        $secure.Dispose()
        if ($key.Length -lt 20) { return $null }
        $hash = -join ([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::ASCII.GetBytes($key)) |
                       ForEach-Object { $_.ToString('x2') })
        $key = $null
        return $hash
    } catch {
        return $null
    }
}

Write-Host '=== 하루 1편 자동 초안: 주 1회 자동 실행 허용 ==='
$geminiSha = if (Test-Path -LiteralPath $geminiFile -PathType Leaf) { Get-KeySha $geminiFile } else { $null }
$tavilySha = if (Test-Path -LiteralPath $tavilyFile -PathType Leaf) { Get-KeySha $tavilyFile } else { $null }
if ($null -eq $geminiSha -or $null -eq $tavilySha) {
    Write-Host '저장된 Gemini 또는 Tavily 키가 없습니다. 먼저 "AI블로그-Gemini무료-실행.cmd"를 한 번 실행해 두 키를 저장하세요.'
    exit 1
}
Write-Host '아래 세 가지를 직접 확인한 뒤 답하세요.'
Write-Host '  1) Google AI Studio(https://aistudio.google.com/usage): 이 키의 프로젝트가 "무료 등급"이고 결제가 연결되어 있지 않음'
Write-Host '  2) Tavily(https://app.tavily.com): 무료 요금제(Researcher)이고 결제 수단이 없음'
Write-Host '  3) Claude: 구독 설정에서 추가 사용량(크레딧)이 꺼져 있음'
Write-Host '허용하면 앞으로 7일 동안 하루 1번, 글 1편에 Tavily 검색 최대 2회, Gemini 원고 1건, Claude 대조 최대 3회를'
Write-Host '사람의 화면 동의 없이 사용합니다. 공개 게시는 하지 않습니다. 키를 바꾸면 다시 허용해야 합니다.'
foreach ($question in @('1) Gemini 무료 등급·결제 미연결을 오늘 확인했습니까? (y/n)',
                        '2) Tavily 무료 요금제·결제 수단 없음을 오늘 확인했습니까? (y/n)',
                        '3) Claude 추가 사용량이 꺼져 있고, 7일 동안 자동 실행을 허용합니까? (y/n)')) {
    $answer = Read-Host $question
    if ($answer -notin @('y', 'Y')) {
        Write-Host '허용하지 않았습니다. 자동 실행은 외부 호출 없이 멈춰 있습니다.'
        exit 1
    }
}
$now = Get-Date
$permit = [ordered]@{
    version = 1
    confirmed_at = $now.ToString('yyyy-MM-ddTHH:mm:sszzz')
    days = 7
    gemini_key_sha256 = $geminiSha
    tavily_key_sha256 = $tavilySha
}
New-Item -ItemType Directory -Path $autoDir -Force | Out-Null
$temporary = $permitFile + '.tmp'
Set-Content -LiteralPath $temporary -Value ($permit | ConvertTo-Json) -Encoding UTF8
Move-Item -LiteralPath $temporary -Destination $permitFile -Force
Write-Host ('허용을 기록했습니다. ' + $now.AddDays(7).ToString('yyyy-MM-dd HH:mm') + '까지 유효합니다.')
