# Polymarket Bot Run Script for Windows

param(
    [string]$Mode = "--simulate",
    [string]$Strategies = "--all"
)

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location "$ScriptDir\.."

# Activate virtual environment if it exists
if (Test-Path "venv\Scripts\Activate.ps1") {
    .\venv\Scripts\Activate.ps1
}

Write-Host "Starting Polymarket Bot..."
Write-Host "Mode: $Mode"
Write-Host "Strategies: $Strategies"
Write-Host ""

Set-Location src
$env:PYTHONPATH = "."
python -m bot.main $Mode $Strategies
