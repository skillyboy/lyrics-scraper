$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$logDir = Join-Path $projectRoot "logs"
$envFile = Join-Path $projectRoot ".env"
$pidFile = Join-Path $projectRoot "logs\lyrics-scraper.pid"
$maxNewArtists = 25
$minFans = 3000
$retrySleepSeconds = 300
$completeSleepSeconds = 900
$retryKnownNotFoundEvery = 12

New-Item -ItemType Directory -Path $logDir -Force | Out-Null
Set-Location -LiteralPath $projectRoot

if (Test-Path -LiteralPath $envFile) {
    Get-Content -LiteralPath $envFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith("#") -and $line -match "^([^=]+)=(.*)$") {
            $name = $Matches[1].Trim()
            $value = $Matches[2].Trim().Trim('"').Trim("'")
            [Environment]::SetEnvironmentVariable($name, $value, "Process")
        }
    }
}

if (-not $env:GENIUS_TOKEN) {
    throw "GENIUS_TOKEN is not set. Add GENIUS_TOKEN=your_token to .env, then start this script again."
}

function Invoke-ScraperStep {
    param(
        [string]$Name,
        [scriptblock]$Command
    )

    Write-Host "--- $Name started at $(Get-Date -Format o) ---"
    try {
        & $Command
        if ($LASTEXITCODE -ne 0) {
            Write-Host "--- $Name failed with exit code $LASTEXITCODE ---"
            return $false
        }
        Write-Host "--- $Name finished at $(Get-Date -Format o) ---"
        return $true
    }
    catch {
        Write-Host "--- $Name threw: $($_.Exception.Message) ---"
        return $false
    }
}

$PID | Set-Content -LiteralPath $pidFile -Encoding ascii
$timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$logPath = Join-Path $logDir "lyrics-scraper-forever-$timestamp.log"

Start-Transcript -Path $logPath -Append | Out-Null
try {
    $pass = 1
    while ($true) {
        Write-Host "===== Local scraper pass $pass started at $(Get-Date -Format o) ====="

        $discoverOk = Invoke-ScraperStep "Artist discovery" {
            python .\scripts\discover_artists.py --max-new $maxNewArtists --min-fans $minFans
        }
        $discogOk = Invoke-ScraperStep "Discography build" {
            python .\afro_discographies.py --file .\artists.txt --include-singles
        }
        $lyricsArgs = @(".\lyrics_scraper.py")
        if ($retryKnownNotFoundEvery -gt 0 -and ($pass % $retryKnownNotFoundEvery) -ne 0) {
            $lyricsArgs += "--skip-known-not-found"
        }
        $lyricsOk = Invoke-ScraperStep "Lyrics scrape" {
            python $lyricsArgs
        }
        $catalogOk = Invoke-ScraperStep "Country catalog / mind map" {
            python .\scripts\build_catalog.py
        }
        $logsOk = Invoke-ScraperStep "Log self-improvement report" {
            python .\scripts\analyze_logs.py
        }

        if (-not ($discoverOk -and $discogOk -and $lyricsOk -and $catalogOk -and $logsOk)) {
            Write-Host "One or more steps failed. Progress is preserved; retrying after $retrySleepSeconds seconds."
            $pass += 1
            Start-Sleep -Seconds $retrySleepSeconds
            continue
        }

        $pass += 1
        python .\scripts\lyrics_status.py --fail-if-incomplete
        if ($LASTEXITCODE -eq 0) {
            Write-Host "All currently known artists are complete. Sleeping $completeSleepSeconds seconds, then discovering more artists."
            Start-Sleep -Seconds $completeSleepSeconds
            continue
        }

        Write-Host "Still incomplete. Sleeping $retrySleepSeconds seconds before the next pass."
        Start-Sleep -Seconds $retrySleepSeconds
    }
}
finally {
    if (Test-Path -LiteralPath $pidFile) {
        Remove-Item -LiteralPath $pidFile -Force
    }
    Stop-Transcript | Out-Null
}
