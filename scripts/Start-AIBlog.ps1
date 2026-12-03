[CmdletBinding()]
param(
    # Pass GEMINI_FREE_* and GEMINI_API_KEY from the user's environment and allow
    # HTTPS to the Gemini endpoint only. Everything else stays offline.
    [switch]$GeminiFree
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$app = Join-Path $root 'app.py'
$seoul = [TimeZoneInfo]::FindSystemTimeZoneById('Korea Standard Time')
$period = [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $seoul).ToString('yyyy-MM')
$ledger = Join-Path $root ('data\private\tavily_budget_' + $period + '.sqlite3')
$port = 8501
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Open a non-administrator PowerShell and run this script there.'
}
foreach ($required in $python, $app) {
    if (!(Test-Path -LiteralPath $required -PathType Leaf)) {
        throw ('A required local file is missing: ' + $required)
    }
}
if (!(Test-Path -LiteralPath (Split-Path -Parent $ledger) -PathType Container)) {
    throw ('The local data folder is missing: ' + (Split-Path -Parent $ledger))
}
if (!(Test-Path -LiteralPath $ledger -PathType Leaf)) {
    # The app opens the ledger read/write only and never creates it, so Tavily stays blocked.
    Write-Warning ('No Tavily ledger for ' + $period + '. Tavily search stays blocked until it is initialized.')
}

$lock = $null
$originalLocation = Get-Location
$saved = @{}
try {
    try {
        $lock = [IO.File]::Open((Join-Path $root '.aiblog-offline-start.lock'),
                              [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    } catch [IO.IOException] {
        throw 'Another launcher is active, or the launch lock is inaccessible.'
    }
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $port)
    try {
        $listener.Start()
    } catch [Net.Sockets.SocketException] {
        throw ('Local port ' + $port + ' is already in use or cannot be opened. Close the other app and retry.')
    } finally {
        $listener.Stop()
    }

    $remove = @(Get-ChildItem Env: | Where-Object {
        ($_.Name -match '^(TAVILY_|OPENAI_|GOOGLE_|GEMINI_|BLOGGER_|PYTHON|AIBLOG_)' -or
         $_.Name -eq 'GOOGLE_APPLICATION_CREDENTIALS') -and
        -not ($GeminiFree -and ($_.Name -match '^GEMINI_FREE_' -or $_.Name -eq 'GEMINI_API_KEY'))
    } | Select-Object -ExpandProperty Name)
    $set = @{
        TAVILY_ENABLE_NETWORK = '0'
        TAVILY_LEDGER_PATH = $ledger
        STREAMLIT_BROWSER_GATHER_USAGE_STATS = 'false'
        PIP_DISABLE_PIP_VERSION_CHECK = '1'
    }
    foreach ($name in (@($remove) + @($set.Keys) | Sort-Object -Unique)) {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $set[$name], 'Process')
    }
    # PowerShell 5.1 drops empty native arguments, so '-' means "no external host".
    $allowedHosts = if ($GeminiFree) { 'generativelanguage.googleapis.com' } else { '-' }
    Set-Location -LiteralPath $root
    $bootstrap = @'
import ipaddress
import socket
import sys

ALLOWED_HOSTS = frozenset(name for name in sys.argv[2].split(",") if name not in ("", "-"))
allowed_ips = set()

def local(host):
    if host in (None, "", "localhost", b"localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False

def checked(address):
    host = address[0]
    if local(host) or (host in allowed_ips and address[1] == 443):
        return
    raise OSError("External network is disabled in this launcher.")

def guard(method, select_address):
    def invoke(sock, *args, **kwargs):
        checked(select_address(*args, **kwargs))
        return method(sock, *args, **kwargs)
    return invoke

for name in ("connect", "connect_ex"):
    setattr(socket.socket, name, guard(getattr(socket.socket, name), lambda address: address))
socket.socket.sendto = guard(socket.socket.sendto, lambda *args: args[-1])
resolve = socket.getaddrinfo
def resolve_guarded(host, port=None, *args, **kwargs):
    if local(host):
        return resolve(host, port, *args, **kwargs)
    name = host.decode("ascii", "replace") if isinstance(host, bytes) else host
    if name not in ALLOWED_HOSTS or str(port) not in ("443", "https"):
        raise OSError("External network is disabled in this launcher.")
    infos = resolve(host, port, *args, **kwargs)
    allowed_ips.update(info[4][0] for info in infos)
    return infos
socket.getaddrinfo = resolve_guarded

from streamlit.web.cli import main
sys.argv = ["streamlit", "run", sys.argv[1], "--server.address=127.0.0.1",
            "--server.port=8501", "--server.headless=true", "--server.fileWatcherType=none",
            "--browser.gatherUsageStats=false"]
main()
'@
    if ($GeminiFree) {
        $present = @(Get-ChildItem Env: | Where-Object { $_.Name -match '^GEMINI_FREE_' -or $_.Name -eq 'GEMINI_API_KEY' } |
                     Select-Object -ExpandProperty Name | Sort-Object)
        Write-Host ('AI Blog (Gemini free; other networks off): http://127.0.0.1:' + $port)
        Write-Host ('Gemini variables present: ' + $(if ($present) { $present -join ', ' } else { 'none' }))
    } else {
        Write-Host ('AI Blog (offline): http://127.0.0.1:' + $port)
    }
    $bootstrap | & $python -I -B - $app $allowedHosts
    if ($LASTEXITCODE -ne 0) {
        throw ('Streamlit exited with code ' + $LASTEXITCODE + '. Review the messages above.')
    }
} finally {
    foreach ($name in $saved.Keys) {
        [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process')
    }
    Set-Location -LiteralPath $originalLocation.Path
    if ($null -ne $lock) { $lock.Dispose() }
}
