$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$pidFile = Join-Path $projectRoot "logs\lyrics-scraper.pid"

if (-not (Test-Path -LiteralPath $pidFile)) {
    Write-Host "No local scraper PID file found."
    exit 0
}

$processId = (Get-Content -LiteralPath $pidFile -Raw).Trim()
if (-not $processId) {
    Remove-Item -LiteralPath $pidFile -Force
    Write-Host "PID file was empty; removed it."
    exit 0
}

$process = Get-Process -Id ([int]$processId) -ErrorAction SilentlyContinue
if (-not $process) {
    Remove-Item -LiteralPath $pidFile -Force
    Write-Host "Scraper process is not running; removed stale PID file."
    exit 0
}

Stop-Process -Id $process.Id -Force
Remove-Item -LiteralPath $pidFile -Force
Write-Host "Stopped local scraper process $($process.Id)."
