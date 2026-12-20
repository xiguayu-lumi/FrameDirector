param([switch]$Demo)
& "$PSScriptRoot\..\start_framedirector.ps1" -Demo:$Demo
exit $LASTEXITCODE
