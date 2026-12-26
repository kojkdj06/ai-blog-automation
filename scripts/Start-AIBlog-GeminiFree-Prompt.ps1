# Gemini 무료 모드 대화형 실행기.
# 사람이 AI Studio에서 무료 등급을 확인했음을 답하고, 키는 현재 Windows 사용자 전용(DPAPI)으로 저장해 재사용한다.
# 저장 위치는 저장소·data 폴더 밖의 %LOCALAPPDATA%이며 평문으로는 저장하지 않는다.
# 키는 화면·로그·파일명에 출력하지 않고, 실행 중에는 이 프로세스의 환경변수에만 두며 종료 시 제거한다.
# -Blogger: Blogger 비공개 초안 화면용 Google 호스트 2개만 추가로 연다(Start-AIBlog.ps1 -Blogger 참고).
# -ClaudeReview: 간편 검수에 구독 AI(Claude CLI) 의견 받기 칸을 켠다(Start-AIBlog.ps1 -ClaudeReview 참고).
param([switch]$Blogger, [switch]$ClaudeReview)
$ErrorActionPreference = 'Stop'
$names = 'GEMINI_API_KEY', 'GEMINI_FREE_KEY_SHA256', 'GEMINI_FREE_CONFIRMED_AT', 'GEMINI_FREE_LIMITS', 'GEMINI_FREE_ENABLE'
$minKeyLength = 20
if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    Write-Host '%LOCALAPPDATA%를 찾을 수 없어 키 저장 위치를 정할 수 없습니다.'
    exit 1
}
$storeDir = Join-Path $env:LOCALAPPDATA 'AIBlogAutomation\gemini-free-v1'
$storeFile = Join-Path $storeDir 'gemini-key.dpapi'

function Read-NewKey {
    $secure = Read-Host 'Gemini API 키 (마우스 오른쪽 클릭으로 붙여넣기, 화면에 표시되지 않음)' -AsSecureString
    if ($null -eq $secure -or $secure.Length -lt $minKeyLength) {
        $length = if ($null -eq $secure) { 0 } else { $secure.Length }
        Write-Host ('입력된 키가 ' + $length + '자입니다. 붙여넣기가 안 된 것 같습니다. 창을 닫고 다시 실행하세요.')
        exit 1
    }
    return $secure
}

function Save-StoredKey($secure) {
    $temporary = $storeFile + '.tmp'
    try {
        New-Item -ItemType Directory -Path $storeDir -Force | Out-Null
        # ConvertFrom-SecureString 기본 방식 = DPAPI(현재 Windows 사용자·이 PC 전용).
        Set-Content -LiteralPath $temporary -Value (ConvertFrom-SecureString -SecureString $secure) -Encoding ASCII
        Move-Item -LiteralPath $temporary -Destination $storeFile -Force
        Write-Host '키를 현재 Windows 사용자 전용(DPAPI)으로 저장했습니다. 저장소·data 폴더에는 저장하지 않습니다.'
    } catch {
        Remove-Item -LiteralPath $temporary -Force -ErrorAction SilentlyContinue
        Write-Host '키를 저장하지 못했습니다. 이번 실행에서만 사용하고 다음 실행 때 다시 입력해야 합니다.'
    }
}

function Read-StoredKey {
    # 실패(다른 계정·다른 PC·손상)하면 $null. 오류 내용은 출력하지 않는다.
    try {
        $text = (Get-Content -LiteralPath $storeFile -Raw -Encoding ASCII).Trim()
        $secure = ConvertTo-SecureString -String $text
        if ($secure.Length -lt $minKeyLength) { return $null }
        return $secure
    } catch {
        return $null
    }
}

Write-Host '=== AI 블로그 (Gemini 무료 모드) ==='
Write-Host '실행 전 Google AI Studio(https://aistudio.google.com/usage)에서 직접 확인하세요.'
Write-Host '  1) 사용할 키의 프로젝트가 "무료 등급"으로 표시되는지'
Write-Host '  2) 오늘 남은 무료 한도가 앱 상한(분당 2건·입력 128,000토큰, 하루 10건) 이상인지'

$secure = $null
if (Test-Path -LiteralPath $storeFile -PathType Leaf) {
    Write-Host '저장된 Gemini 키가 있습니다.'
    $choice = Read-Host 'Enter=계속 / r=키 다시 입력 / d=저장된 키 삭제'
    if ($choice -in @('d', 'D')) {
        Remove-Item -LiteralPath $storeFile -Force
        Write-Host '저장된 키를 삭제했습니다. 다시 실행하면 키를 새로 입력합니다.'
        exit 0
    } elseif ($choice -in @('r', 'R')) {
        $secure = Read-NewKey
        Save-StoredKey $secure
    } elseif ([string]::IsNullOrEmpty($choice)) {
        $secure = Read-StoredKey
        if ($null -eq $secure) {
            Write-Host '저장된 키를 복호화하지 못했습니다(다른 Windows 계정이거나 파일이 손상됨). 자동으로 다시 시도하지 않습니다.'
            Write-Host '다시 실행해 r을 선택하고 키를 새로 입력하거나, d로 저장된 키를 삭제하세요.'
            exit 1
        }
    } else {
        Write-Host 'Enter, r, d 중 하나만 입력할 수 있습니다. 다시 실행하세요.'
        exit 1
    }
} else {
    $secure = Read-NewKey
    Save-StoredKey $secure
}

$answer = Read-Host '두 가지를 오늘 직접 확인했습니까? (y/n)'
if ($answer -notin @('y', 'Y')) {
    Write-Host '확인 후 다시 실행하세요. Gemini 없이 쓰려면 오프라인 실행 파일을 사용하세요.'
    exit 1
}
# --- Tavily "자료 찾기" (선택). 키가 없거나 확인하지 않으면 건너뛰고 Tavily 없이 그대로 실행한다. ---
# 키는 Gemini 키와 같은 방식(DPAPI)으로 %LOCALAPPDATA%\AIBlogAutomation\tavily-free-v1 에만 저장한다.
$tavilyDir = Join-Path $env:LOCALAPPDATA 'AIBlogAutomation\tavily-free-v1'
$tavilyFile = Join-Path $tavilyDir 'tavily-key.dpapi'
$tavilyConfirmFile = Join-Path $tavilyDir 'free-plan-confirmed.txt'
$tavilyNames = 'TAVILY_API_KEY', 'TAVILY_FREE_KEY_SHA256', 'TAVILY_FREE_CONFIRMED_PERIOD', 'TAVILY_ENABLE_NETWORK', 'TAVILY_LEDGER_PATH'
$tavilyMinLength = 20

function Get-TavilyKey {
    # 반환: 사용할 SecureString 또는 $null(건너뜀). 어떤 경우에도 실행은 계속된다.
    if (Test-Path -LiteralPath $tavilyFile -PathType Leaf) {
        Write-Host '저장된 Tavily 키가 있습니다.'
        $tavilyChoice = Read-Host 'Tavily: Enter=저장된 키 사용 / r=키 다시 입력 / d=저장된 키 삭제(이번에는 Tavily 없이 실행)'
        if ($tavilyChoice -in @('d', 'D')) {
            Remove-Item -LiteralPath $tavilyFile -Force
            Remove-Item -LiteralPath $tavilyConfirmFile -Force -ErrorAction SilentlyContinue
            Write-Host '저장된 Tavily 키를 삭제했습니다. Tavily 없이 실행합니다.'
            return $null
        }
        if ([string]::IsNullOrEmpty($tavilyChoice)) {
            try {
                $stored = ConvertTo-SecureString -String ((Get-Content -LiteralPath $tavilyFile -Raw -Encoding ASCII).Trim())
            } catch {
                $stored = $null
            }
            if ($null -eq $stored -or $stored.Length -lt $tavilyMinLength) {
                Write-Host '저장된 Tavily 키를 복호화하지 못했습니다. Tavily 없이 실행합니다(r로 다시 입력할 수 있습니다).'
                return $null
            }
            return $stored
        }
        if ($tavilyChoice -notin @('r', 'R')) {
            Write-Host 'Enter, r, d 중 하나만 입력할 수 있습니다. Tavily 없이 실행합니다.'
            return $null
        }
    }
    $entered = Read-Host 'Tavily API 키 (자료 찾기용, 화면에 표시되지 않음. 쓰지 않으려면 Enter만 누르세요)' -AsSecureString
    if ($null -eq $entered -or $entered.Length -eq 0) {
        Write-Host 'Tavily 키를 입력하지 않았습니다. 자료 찾기 없이 실행합니다.'
        return $null
    }
    if ($entered.Length -lt $tavilyMinLength) {
        Write-Host ('입력된 Tavily 키가 ' + $entered.Length + '자입니다. 붙여넣기가 안 된 것 같습니다. Tavily 없이 실행합니다.')
        return $null
    }
    try {
        New-Item -ItemType Directory -Path $tavilyDir -Force | Out-Null
        $temporary = $tavilyFile + '.tmp'
        Set-Content -LiteralPath $temporary -Value (ConvertFrom-SecureString -SecureString $entered) -Encoding ASCII
        Move-Item -LiteralPath $temporary -Destination $tavilyFile -Force
        Write-Host 'Tavily 키를 현재 Windows 사용자 전용(DPAPI)으로 저장했습니다.'
    } catch {
        Remove-Item -LiteralPath ($tavilyFile + '.tmp') -Force -ErrorAction SilentlyContinue
        Write-Host 'Tavily 키를 저장하지 못했습니다. 이번 실행에서만 사용합니다.'
    }
    return $entered
}

$useTavily = $false
$tavilySecure = $null
try { $tavilySecure = Get-TavilyKey } catch { $tavilySecure = $null }
if ($null -ne $tavilySecure) {
    $tavilyBstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($tavilySecure)
    try {
        $tavilyKey = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($tavilyBstr)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($tavilyBstr)
    }
    $tavilySecure.Dispose()
    $tavilySha = -join ([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::ASCII.GetBytes($tavilyKey)) |
                        ForEach-Object { $_.ToString('x2') })
    $seoul = [TimeZoneInfo]::FindSystemTimeZoneById('Korea Standard Time')
    $tavilyPeriod = [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $seoul).ToString('yyyy-MM')
    $confirmed = $false
    if (Test-Path -LiteralPath $tavilyConfirmFile -PathType Leaf) {
        $confirmed = ((Get-Content -LiteralPath $tavilyConfirmFile -Raw -Encoding ASCII).Trim() -eq ($tavilyPeriod + ' ' + $tavilySha))
    }
    if (-not $confirmed) {
        $tavilyAnswer = Read-Host ('Tavily 무료 요금제(Researcher)이고 결제 수단이 없음을 확인했습니까? 매달 1회 확인합니다. (y/n)')
        if ($tavilyAnswer -in @('y', 'Y')) {
            try {
                New-Item -ItemType Directory -Path $tavilyDir -Force | Out-Null
                Set-Content -LiteralPath $tavilyConfirmFile -Value ($tavilyPeriod + ' ' + $tavilySha) -Encoding ASCII
            } catch { }
            $confirmed = $true
        } else {
            Write-Host '확인하지 않아 이번 실행에서는 자료 찾기를 끕니다.'
        }
    }
    if ($confirmed) {
        $env:TAVILY_API_KEY = $tavilyKey
        $env:TAVILY_FREE_KEY_SHA256 = $tavilySha
        $env:TAVILY_FREE_CONFIRMED_PERIOD = $tavilyPeriod
        $env:TAVILY_ENABLE_NETWORK = '1'
        $env:TAVILY_LEDGER_PATH = Join-Path $tavilyDir ('tavily_budget_' + $tavilyPeriod + '.sqlite3')
        $useTavily = $true
        Write-Host '자료 찾기를 켰습니다. 월 100회 검색 한도는 앱이 원장으로 관리합니다.'
    }
    $tavilyKey = $null
}

$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
$secure.Dispose()
try {
    $sha = [Security.Cryptography.SHA256]::Create()
    $env:GEMINI_FREE_KEY_SHA256 = -join ($sha.ComputeHash([Text.Encoding]::ASCII.GetBytes($key)) | ForEach-Object { $_.ToString('x2') })
    $env:GEMINI_API_KEY = $key
    $key = $null
    $env:GEMINI_FREE_CONFIRMED_AT = (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz')
    $env:GEMINI_FREE_LIMITS = '{"rpm":2,"input_tpm":128000,"rpd":10,"requests_month":100,"input_tpd":256000,"output_tpd":20000}'
    $env:GEMINI_FREE_ENABLE = '1'
    Write-Host '확인 시각을 기록했습니다. 8시간 후 또는 미국 태평양 날짜가 바뀌는 시각(한국 시간 오후 5시, 서머타임 기간 오후 4시) 중 먼저 오는 때에 만료됩니다.'
    Write-Host '잠시 후 브라우저가 열립니다. 종료할 때는 이 창에서 Ctrl+C를 누르세요.'
    Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', 'timeout /t 8 /nobreak >nul & start http://127.0.0.1:8501' -WindowStyle Hidden
    if ($useTavily) {
        & (Join-Path $PSScriptRoot 'Start-AIBlog.ps1') -GeminiFree -Tavily -Blogger:$Blogger -ClaudeReview:$ClaudeReview
    } else {
        & (Join-Path $PSScriptRoot 'Start-AIBlog.ps1') -GeminiFree -Blogger:$Blogger -ClaudeReview:$ClaudeReview
    }
} finally {
    foreach ($name in ($names + $tavilyNames)) { Remove-Item -Path ('Env:' + $name) -ErrorAction SilentlyContinue }
}
