[CmdletBinding()]
param(
    # Pass GEMINI_FREE_* and GEMINI_API_KEY from the user's environment and allow
    # public HTTPS (port 443, public IPs only) for Gemini and web collection.
    # Offline mode (no switch) keeps all external networking off.
    [switch]$GeminiFree,
    # Keep the TAVILY_* variables the prompt script set (key, free-plan check, ledger under %LOCALAPPDATA%) and
    # open api.tavily.com as the one extra API host. Only valid together with -GeminiFree.
    [switch]$Tavily,
    # Add exactly two Google hosts for the Blogger private-draft screen: oauth2.googleapis.com (token exchange/refresh)
    # and www.googleapis.com (Blogger API v3). Works with offline or -GeminiFree. No GOOGLE_*/BLOGGER_* variables are
    # passed in; the OAuth client JSON is chosen on screen from a file outside the repository.
    [switch]$Blogger,
    # Show the subscription AI evidence check (Claude Code CLI, subscription login only) in the simple review screen.
    # Sets AIBLOG_SUBSCRIPTION_REVIEW=claude_cli. Nothing is sent until the button on that screen is clicked. The app
    # strips API-key variables before running claude, checks 'claude auth status' and never falls back to another AI
    # or an API key. claude is a separate program, so network_guard.py does not limit it: only valid with -GeminiFree.
    [switch]$ClaudeReview
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$app = Join-Path $root 'app.py'
$seoul = [TimeZoneInfo]::FindSystemTimeZoneById('Korea Standard Time')
$period = [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $seoul).ToString('yyyy-MM')
$ledger = Join-Path $root ('data\private\tavily_budget_' + $period + '.sqlite3')
if ($Tavily -and -not $GeminiFree) { throw 'The -Tavily switch needs -GeminiFree.' }
if ($ClaudeReview -and -not $GeminiFree) { throw 'The -ClaudeReview switch needs -GeminiFree.' }
if ($Tavily) { $ledger = $env:TAVILY_LEDGER_PATH }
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
if (-not $Tavily -and !(Test-Path -LiteralPath (Split-Path -Parent $ledger) -PathType Container)) {
    throw ('The local data folder is missing: ' + (Split-Path -Parent $ledger))
}
if (-not $Tavily -and !(Test-Path -LiteralPath $ledger -PathType Leaf)) {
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
        -not ($GeminiFree -and ($_.Name -match '^GEMINI_FREE_' -or $_.Name -eq 'GEMINI_API_KEY')) -and
        -not ($Tavily -and $_.Name -in @('TAVILY_API_KEY', 'TAVILY_FREE_KEY_SHA256', 'TAVILY_FREE_CONFIRMED_PERIOD',
                                         'TAVILY_ENABLE_NETWORK', 'TAVILY_LEDGER_PATH'))
    } | Select-Object -ExpandProperty Name)
    $set = @{
        TAVILY_ENABLE_NETWORK = '0'
        TAVILY_LEDGER_PATH = $ledger
        STREAMLIT_BROWSER_GATHER_USAGE_STATS = 'false'
        PIP_DISABLE_PIP_VERSION_CHECK = '1'
    }
    if ($Tavily) { $set.Remove('TAVILY_ENABLE_NETWORK'); $set.Remove('TAVILY_LEDGER_PATH') }
    if ($ClaudeReview) { $set['AIBLOG_SUBSCRIPTION_REVIEW'] = 'claude_cli' }
    foreach ($name in (@($remove) + @($set.Keys) | Sort-Object -Unique)) {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $set[$name], 'Process')
    }
    # PowerShell 5.1 drops empty native arguments, so '-' means "offline: no external host".
    # public-https: only public IPs on port 443; rules live in network_guard.py.
    $networkMode = if ($Tavily) { 'public-https-tavily' } elseif ($GeminiFree) { 'public-https' } else { '-' }
    # '+blogger' adds only the two Blogger hosts (network_guard.BLOGGER_HOSTS) to whichever mode is above.
    if ($Blogger) { $networkMode = $networkMode + '+blogger' }
    Set-Location -LiteralPath $root
    $bootstrap = @'
import importlib
import sys

# argv: app path, mode ("public-https", "public-https-tavily" or "-" for offline, optionally + "+blogger"),
# project root. -I removed the project root from sys.path.
sys.path.insert(0, sys.argv[3])
mode, _, extra = sys.argv[2].partition("+")
if extra not in ("", "blogger"):
    raise SystemExit("Unknown network mode.")
importlib.import_module("network_guard").install(public_https=mode.startswith("public-https"),
                                                  tavily=(mode == "public-https-tavily"),
                                                  blogger=(extra == "blogger"))

from streamlit.web.cli import main
sys.argv = ["streamlit", "run", sys.argv[1], "--server.address=127.0.0.1",
            "--server.port=8501", "--server.headless=true", "--server.fileWatcherType=none",
            "--browser.gatherUsageStats=false"]
main()
'@
    if ($GeminiFree) {
        $present = @(Get-ChildItem Env: | Where-Object { $_.Name -match '^GEMINI_FREE_' -or $_.Name -eq 'GEMINI_API_KEY' } |
                     Select-Object -ExpandProperty Name | Sort-Object)
        Write-Host ('AI Blog (Gemini free; public HTTPS 443 only): http://127.0.0.1:' + $port)
        Write-Host ('Gemini variables present: ' + $(if ($present) { $present -join ', ' } else { 'none' }))
    } else {
        Write-Host ('AI Blog (offline): http://127.0.0.1:' + $port)
    }
    if ($ClaudeReview) {
        Write-Host 'Claude check in step 4: subscription login only, API key variables removed, runs only when you click its button.'
    }
    if ($Blogger) {
        Write-Host 'Blogger private-draft mode: only oauth2.googleapis.com and www.googleapis.com are added (port 443).'
    }
    $bootstrap | & $python -I -B - $app $networkMode $root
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
