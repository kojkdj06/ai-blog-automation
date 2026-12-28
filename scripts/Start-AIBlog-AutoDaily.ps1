# 하루 1편 자동 초안: 화면 없이 1회 실행(대화 없음). 작업 스케줄러 또는 사람이 직접 실행한다.
# - 저장된 Gemini·Tavily 키(DPAPI)를 이 프로세스의 환경변수에만 넣고, 끝나면 지운다. 키는 출력하지 않는다.
# - 사람이 주 1회 남긴 허용(permit.json)과 키 SHA-256이 맞는지는 Python(auto_daily.permit_problem)이 확인하고,
#   맞지 않으면 외부 호출 없이 결과 파일만 남긴다.
# - 네트워크는 앱과 같은 network_guard(공개 IP·443만)로 막는다. Claude 구독 대조는 켜지 않는다(무인 실행 미사용,
#   사람이 앱 간편 검수의 'AI 의견 받기' 버튼으로만). AIBLOG_·ANTHROPIC_ 변수는 지운 채 실행한다.
# - Blogger 호스트는 열지 않는다(업로드는 아직 없음).
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$runner = Join-Path $root 'auto_daily.py'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if ([Security.Principal.WindowsPrincipal]::new($identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this without administrator rights.'
}
foreach ($required in $python, $runner) {
    if (!(Test-Path -LiteralPath $required -PathType Leaf)) { throw ('A required local file is missing: ' + $required) }
}
if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) { throw '%LOCALAPPDATA% is missing.' }
$base = Join-Path $env:LOCALAPPDATA 'AIBlogAutomation'
$tavilyDir = Join-Path $base 'tavily-free-v1'

function Read-Key($file) {
    # 실패하면 $null(다른 계정·다른 PC·손상). 오류 내용은 출력하지 않는다.
    try {
        $secure = ConvertTo-SecureString -String ((Get-Content -LiteralPath $file -Raw -Encoding ASCII).Trim())
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        try { $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
        finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
        $secure.Dispose()
        if ($key.Length -lt 20) { return $null }
        return $key
    } catch {
        return $null
    }
}

function Get-Sha($text) {
    return -join ([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::ASCII.GetBytes($text)) |
                  ForEach-Object { $_.ToString('x2') })
}

$saved = @{}
try {
    $remove = @(Get-ChildItem Env: | Where-Object {
        $_.Name -match '^(TAVILY_|OPENAI_|GOOGLE_|GEMINI_|BLOGGER_|PYTHON|AIBLOG_|ANTHROPIC_)'
    } | Select-Object -ExpandProperty Name)
    $seoul = [TimeZoneInfo]::FindSystemTimeZoneById('Korea Standard Time')
    $period = [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $seoul).ToString('yyyy-MM')
    $set = @{
        AIBLOG_AUTO_DAILY = '1'
        PIP_DISABLE_PIP_VERSION_CHECK = '1'
    }
    $geminiKey = Read-Key (Join-Path $base 'gemini-free-v1\gemini-key.dpapi')
    if ($null -ne $geminiKey) {
        $set['GEMINI_API_KEY'] = $geminiKey
        $set['GEMINI_FREE_KEY_SHA256'] = Get-Sha $geminiKey
        # 화면 실행 파일의 '오늘 확인 y' 자리. 유효성은 Python이 주 1회 허용(permit.json)으로 다시 확인한다.
        $set['GEMINI_FREE_CONFIRMED_AT'] = (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz')
        $set['GEMINI_FREE_LIMITS'] = '{"rpm":2,"input_tpm":128000,"rpd":10,"requests_month":100,"input_tpd":256000,"output_tpd":20000}'
        $set['GEMINI_FREE_ENABLE'] = '1'
    }
    $tavilyKey = Read-Key (Join-Path $tavilyDir 'tavily-key.dpapi')
    if ($null -ne $tavilyKey) {
        $set['TAVILY_API_KEY'] = $tavilyKey
        $set['TAVILY_FREE_KEY_SHA256'] = Get-Sha $tavilyKey
        $set['TAVILY_FREE_CONFIRMED_PERIOD'] = $period
        $set['TAVILY_ENABLE_NETWORK'] = '1'
        $set['TAVILY_LEDGER_PATH'] = Join-Path $tavilyDir ('tavily_budget_' + $period + '.sqlite3')
    }
    $geminiKey = $null
    $tavilyKey = $null
    foreach ($name in (@($remove) + @($set.Keys) | Sort-Object -Unique)) {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $set[$name], 'Process')
    }
    Set-Location -LiteralPath $root
    $bootstrap = @'
import importlib
import sys

# argv: project root. -I removed the project root from sys.path.
sys.path.insert(0, sys.argv[1])
importlib.import_module("network_guard").install(public_https=True, tavily=True)
import auto_daily
sys.exit(auto_daily.main(["--run"]))
'@
    $bootstrap | & $python -I -B - $root
    exit $LASTEXITCODE
} finally {
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process') }
}
