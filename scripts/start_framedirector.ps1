# FrameDirector delivery launcher (Windows PowerShell 5.1+)
# Starts the FastAPI single-port service using the bundled virtualenv Python
# and prints the reachable LAN IPv4 address(es) for the photographer console
# and the audience-facing /live gallery.

$ErrorActionPreference = 'Stop'

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent $ScriptDir
Set-Location $Root

$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) {
    throw "Bundled virtualenv Python not found at $Python. Create the venv first."
}

$HostValue = if ($env:HOST) { $env:HOST } else { '0.0.0.0' }
$PortValue = if ($env:PORT) { $env:PORT } else { '8000' }

$ipAddresses = @()
try {
    $ipAddresses = @(
        Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop |
            Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
            ForEach-Object { $_.IPAddress }
    )
} catch {
    $ipAddresses = @()
}
if ($ipAddresses.Count -gt 0) {
    Write-Host ("LAN address(es): " + ($ipAddresses -join ', '))
} else {
    Write-Host 'LAN address: unavailable (no non-loopback IPv4 address found)'
}
Write-Host "Serving on http://${HostValue}:${PortValue}"
Write-Host "Director console: http://${HostValue}:${PortValue}/"
Write-Host "Live gallery:     http://${HostValue}:${PortValue}/live"

& $Python -m uvicorn backend.main:app --host $HostValue --port $PortValue
exit $LASTEXITCODE
