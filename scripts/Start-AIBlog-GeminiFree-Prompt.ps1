# Gemini 무료 모드 대화형 실행기.
# 사람이 AI Studio에서 무료 등급을 확인했음을 답하고, 키를 숨김 입력으로 받는다.
# 키는 이 창(프로세스) 메모리에만 두고 파일·로그·명령 기록에 남기지 않는다.
$ErrorActionPreference = 'Stop'
$names = 'GEMINI_API_KEY', 'GEMINI_FREE_KEY_SHA256', 'GEMINI_FREE_CONFIRMED_AT', 'GEMINI_FREE_LIMITS', 'GEMINI_FREE_ENABLE'
Write-Host '=== AI 블로그 (Gemini 무료 모드) ==='
Write-Host '실행 전 Google AI Studio(https://aistudio.google.com/usage)에서 직접 확인하세요.'
Write-Host '  1) 사용할 키의 프로젝트가 "무료 등급"으로 표시되는지'
Write-Host '  2) 오늘 남은 무료 한도가 앱 상한(분당 2건, 하루 10건) 이상인지'
$answer = Read-Host '두 가지를 오늘 직접 확인했습니까? (y/n)'
if ($answer -notin @('y', 'Y')) {
    Write-Host '확인 후 다시 실행하세요. Gemini 없이 쓰려면 오프라인 실행 파일을 사용하세요.'
    exit 1
}
$secure = Read-Host 'Gemini API 키 (마우스 오른쪽 클릭으로 붙여넣기, 화면에 표시되지 않음)' -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
if ($key.Length -lt 20) {
    Write-Host ('입력된 키가 ' + $key.Length + '자입니다. 붙여넣기가 안 된 것 같습니다. 창을 닫고 다시 실행하세요.')
    exit 1
}
try {
    $sha = [Security.Cryptography.SHA256]::Create()
    $env:GEMINI_FREE_KEY_SHA256 = -join ($sha.ComputeHash([Text.Encoding]::ASCII.GetBytes($key)) | ForEach-Object { $_.ToString('x2') })
    $env:GEMINI_API_KEY = $key
    $key = $null
    $env:GEMINI_FREE_CONFIRMED_AT = (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz')
    $env:GEMINI_FREE_LIMITS = '{"rpm":2,"input_tpm":32000,"rpd":10,"requests_month":100,"input_tpd":80000,"output_tpd":20000}'
    $env:GEMINI_FREE_ENABLE = '1'
    Write-Host '확인 시각을 기록했습니다. 8시간 후 또는 미국 태평양 날짜가 바뀌는 시각(한국 시간 오후 5시, 서머타임 기간 오후 4시) 중 먼저 오는 때에 만료됩니다.'
    Write-Host '잠시 후 브라우저가 열립니다. 종료할 때는 이 창에서 Ctrl+C를 누르세요.'
    Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', 'timeout /t 8 /nobreak >nul & start http://127.0.0.1:8501' -WindowStyle Hidden
    & (Join-Path $PSScriptRoot 'Start-AIBlog.ps1') -GeminiFree
} finally {
    foreach ($name in $names) { Remove-Item -Path ('Env:' + $name) -ErrorAction SilentlyContinue }
}
