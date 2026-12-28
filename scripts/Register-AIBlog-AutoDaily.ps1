# 하루 1편 자동 초안: 매일 저녁 7시 예약을 켜거나 끈다(대화형). 외부 호출은 하지 않는다.
# - 예약은 이 계정이 로그온해 있을 때만, 일반 권한으로 실행한다(저장된 키는 이 계정만 풀 수 있음).
# - 7시에 PC가 꺼져 있었으면 다음에 켰을 때 한 번 실행한다. 밀린 날을 몰아서 만들지는 않는다(auto_daily가 하루 1회로 제한).
# - 주 1회 허용이 없거나 만료되면 예약이 돌아도 외부 호출 없이 끝난다.
$ErrorActionPreference = 'Stop'
$name = 'AIBlog-AutoDaily'
$runner = Join-Path $PSScriptRoot 'Start-AIBlog-AutoDaily.ps1'
if (!(Test-Path -LiteralPath $runner -PathType Leaf)) { throw ('A required local file is missing: ' + $runner) }
$existing = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue

if ($existing) {
    Write-Host '하루 1편 자동 초안 예약이 켜져 있습니다(매일 저녁 7시).'
    if ((Read-Host '예약을 끌까요? (y/n)') -in @('y', 'Y')) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host '예약을 껐습니다. 만들어 둔 글과 주제 목록은 그대로 있습니다.'
    } else {
        Write-Host '그대로 두었습니다.'
    }
    exit 0
}

Write-Host '매일 저녁 7시에 자동 초안 1편을 만들도록 이 PC에 예약합니다. 공개 게시는 하지 않습니다.'
if ((Read-Host '예약을 켤까요? (y/n)') -notin @('y', 'Y')) {
    Write-Host '예약하지 않았습니다.'
    exit 0
}
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument (
    '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $runner + '"')
$trigger = New-ScheduledTaskTrigger -Daily -At '19:00'
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
Write-Host '예약을 켰습니다. 끄려면 이 파일을 다시 실행하세요.'
