$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $MyInvocation.MyCommand.Path
$backendDir = Join-Path $repo "backend"
$runtimeDir = Join-Path $repo ".run"
$runtimeFile = Join-Path $runtimeDir "local-services.json"
$backendPython = Join-Path $backendDir ".venv\Scripts\python.exe"
$rootPython = Join-Path $repo ".venv\Scripts\python.exe"

if (-not (Test-Path $backendPython)) {
    $backendPython = (Get-Command python -ErrorAction Stop).Source
}
if (Test-Path $rootPython) {
    & $rootPython -c "import streamlit, pandas, httpx" 2>$null
    if ($LASTEXITCODE -eq 0) { $uiPython = $rootPython }
}
if (-not $uiPython) {
    $uiPython = (Get-Command python -ErrorAction Stop).Source
}
& $backendPython -c "import fastapi, uvicorn, httpx, google.genai" 2>$null
if ($LASTEXITCODE -ne 0) { throw "Backend dependencies are missing. Install backend/requirements.txt into backend/.venv first." }
& $uiPython -c "import streamlit, pandas, httpx" 2>$null
if ($LASTEXITCODE -ne 0) { throw "UI dependencies are missing. Install the repository requirements.txt first." }

New-Item -ItemType Directory -Force -Path $runtimeDir | Out-Null
$prior = $null
if (Test-Path $runtimeFile) {
    try { $prior = Get-Content -LiteralPath $runtimeFile -Raw | ConvertFrom-Json } catch { }
}
function Test-PortFree([int]$port) {
    $listener = $null
    try {
        $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $port)
        $listener.Start()
        return $true
    } catch { return $false }
    finally { if ($listener) { $listener.Stop() } }
}
function Find-FreePort([int]$start) {
    for ($port = $start; $port -lt ($start + 100); $port++) {
        if (Test-PortFree $port) { return $port }
    }
    throw "No free local port was found starting at $start."
}
$backendPort = 8010
$uiPort = 8501
$backendUrl = "http://127.0.0.1:$backendPort"
$uiUrl = "http://127.0.0.1:$uiPort"
$started = @{}

try {
    $backendCurrent = $false
    try {
        $health = Invoke-RestMethod "$backendUrl/api/health" -TimeoutSec 2
        $config = Invoke-RestMethod "$backendUrl/api/config-check" -TimeoutSec 2
        $backendCurrent = ($health.status -eq "ok" -and $config.fallback_ready -eq $true `
            -and $config.max_articles_per_company -eq 1 -and $null -ne $config.outbound_proxy_ready)
    } catch { }
    if (-not $backendCurrent) {
        if (-not (Test-PortFree $backendPort)) { $backendPort = Find-FreePort 8011 }
        $backendUrl = "http://127.0.0.1:$backendPort"
        $env:PYTHONPATH = $backendDir
        $backendProcess = Start-Process -FilePath $backendPython -ArgumentList @(
            "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$backendPort"
        ) -WorkingDirectory $backendDir -WindowStyle Hidden -PassThru `
          -RedirectStandardOutput (Join-Path $runtimeDir "backend.log") `
          -RedirectStandardError (Join-Path $runtimeDir "backend-error.log")
        $started.backend = $backendProcess.Id
        $env:PYTHONPATH = $null
        $ready = $false
        for ($attempt = 0; $attempt -lt 40; $attempt++) {
            Start-Sleep -Milliseconds 500
            try {
                $ready = (Invoke-RestMethod "$backendUrl/api/health" -TimeoutSec 2).status -eq "ok"
                if ($ready) { break }
            } catch { }
        }
        if (-not $ready) { throw "Backend did not become healthy. Inspect .run/backend-error.log." }
    } elseif ($prior -and $prior.backend -and $prior.backend_url -eq $backendUrl) {
        try { Get-Process -Id ([int]$prior.backend) -ErrorAction Stop | Out-Null; $started.backend = [int]$prior.backend } catch { }
    }

    $uiOwned = $false
    if ($prior -and $prior.ui -and $prior.ui_port -eq $uiPort) {
        try { $uiOwned = [bool](Get-Process -Id ([int]$prior.ui) -ErrorAction Stop) } catch { }
    }
    $uiHealthy = $false
    if ($uiOwned) {
        try {
            $uiHealthy = (Invoke-WebRequest "$uiUrl/_stcore/health" -TimeoutSec 2 -UseBasicParsing).StatusCode -eq 200
            if ($uiHealthy) { $started.ui = [int]$prior.ui }
        } catch { }
    }
    if (-not $uiHealthy) {
        if (-not (Test-PortFree $uiPort)) { $uiPort = Find-FreePort 8502 }
        $uiUrl = "http://127.0.0.1:$uiPort"
        $env:COMPETITOR_WATCH_API_URL = $backendUrl
        $uiProcess = Start-Process -FilePath $uiPython -ArgumentList @(
            "-m", "streamlit", "run", "app.py", "--server.address", "127.0.0.1", `
            "--server.port", "$uiPort", "--server.headless", "true", "--browser.gatherUsageStats", "false"
        ) -WorkingDirectory $repo -WindowStyle Hidden -PassThru `
          -RedirectStandardOutput (Join-Path $runtimeDir "ui.log") `
          -RedirectStandardError (Join-Path $runtimeDir "ui-error.log")
        $started.ui = $uiProcess.Id
        $env:COMPETITOR_WATCH_API_URL = $null
        $ready = $false
        for ($attempt = 0; $attempt -lt 40; $attempt++) {
            Start-Sleep -Milliseconds 500
            try {
                $ready = (Invoke-WebRequest "$uiUrl/_stcore/health" -TimeoutSec 2 -UseBasicParsing).StatusCode -eq 200
                if ($ready) { break }
            } catch { }
        }
        if (-not $ready) { throw "Streamlit did not become healthy. Inspect .run/ui-error.log." }
    }

    $started.backend_url = $backendUrl
    $started.ui_url = $uiUrl
    $started.ui_port = $uiPort
    $started | ConvertTo-Json | Set-Content -LiteralPath $runtimeFile -Encoding UTF8
    Write-Host "Backend: $backendUrl"
    Write-Host "Competitor Watch UI: $uiUrl"
    Write-Host "To stop services started by this script: .\stop_local.ps1"
    Write-Host "Open $uiUrl in your browser."
} catch {
    foreach ($service in @("ui", "backend")) {
        if ($started.ContainsKey($service) -and $started[$service] -is [int]) {
            Stop-Process -Id $started[$service] -Force -ErrorAction SilentlyContinue
        }
    }
    throw
}
