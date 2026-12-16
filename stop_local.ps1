$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $MyInvocation.MyCommand.Path
$runtimeFile = Join-Path $repo ".run\local-services.json"
if (-not (Test-Path $runtimeFile)) {
    Write-Host "No services launched by run_local.ps1 are recorded."
    exit 0
}
$services = Get-Content -LiteralPath $runtimeFile -Raw | ConvertFrom-Json
foreach ($service in @("ui", "backend")) {
    $property = $services.PSObject.Properties[$service]
    if ($property -and $property.Value) {
        Stop-Process -Id ([int]$property.Value) -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped $service (PID $($property.Value))."
    }
}
Remove-Item -LiteralPath $runtimeFile -Force
