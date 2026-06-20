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

$allProcesses = Get-CimInstance Win32_Process
$childrenByParent = @{}
foreach ($procInfo in $allProcesses) {
    if (-not $childrenByParent.ContainsKey($procInfo.ParentProcessId)) {
        $childrenByParent[$procInfo.ParentProcessId] = @()
    }
    $childrenByParent[$procInfo.ParentProcessId] += $procInfo.ProcessId
}

$toStop = New-Object System.Collections.Generic.List[int]
function Add-ProcessTree {
    param([int]$TargetProcessId)

    if ($toStop.Contains($TargetProcessId)) {
        return
    }

    $toStop.Add($TargetProcessId)
    if ($childrenByParent.ContainsKey($TargetProcessId)) {
        foreach ($childProcessId in $childrenByParent[$TargetProcessId]) {
            Add-ProcessTree -TargetProcessId $childProcessId
        }
    }
}

Add-ProcessTree -TargetProcessId $process.Id
foreach ($targetProcessId in ($toStop | Sort-Object -Descending)) {
    Stop-Process -Id $targetProcessId -Force -ErrorAction SilentlyContinue
}
Remove-Item -LiteralPath $pidFile -Force
Write-Host "Stopped local scraper process tree rooted at $($process.Id)."
