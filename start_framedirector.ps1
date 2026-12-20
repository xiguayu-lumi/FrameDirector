param([switch]$Demo)
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $python = if (Test-Path .venv\Scripts\python.exe) { '.venv\Scripts\python.exe' }
              elseif ($env:PYTHON) { $env:PYTHON }
              else { 'python' }
    $options = @()
    if ($Demo) { $options += '--demo' }
    & $python scripts/launch.py @options
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
