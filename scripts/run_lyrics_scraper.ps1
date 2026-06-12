$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$logDir = Join-Path $projectRoot "logs"
$envFile = Join-Path $projectRoot ".env"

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
    throw "GENIUS_TOKEN is not set. Add GENIUS_TOKEN=your_token to .env or set it as a user environment variable."
}

$timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$logPath = Join-Path $logDir "lyrics-scraper-$timestamp.log"

Start-Transcript -Path $logPath -Append | Out-Null
try {
    Write-Host "Starting artist discovery at $(Get-Date -Format o)"
    python .\scripts\discover_artists.py --max-new 10 --min-fans 5000

    Write-Host "Starting discography refresh at $(Get-Date -Format o)"
    python .\afro_discographies.py --file .\artists.txt --include-singles

    Write-Host "Starting lyrics refresh at $(Get-Date -Format o)"
    python .\lyrics_scraper.py

    Write-Host "Finished at $(Get-Date -Format o)"
}
finally {
    Stop-Transcript | Out-Null
}
