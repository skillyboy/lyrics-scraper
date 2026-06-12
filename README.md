# Lyrics Scraper

Two-stage Python pipeline for building African artist discographies and fetching
song lyrics.

## What It Does

1. `afro_discographies.py` queries the Deezer public API and writes one CSV per
   artist to `discographies/`, plus `discographies/_ALL_ARTISTS.csv`.
2. `lyrics_scraper.py` reads those CSVs, searches Genius through `lyricsgenius`,
   and saves one lyric text file per song under `lyrics/<Artist>/`.

Both stages are resumable. Existing CSVs and lyric files are skipped on rerun.

## Setup

```powershell
python -m pip install -r requirements.txt
```

For the lyrics stage, create a free Genius API client and set the client access
token:

```powershell
$env:GENIUS_TOKEN = "your_token"
```

For scheduled runs, put the token in a local `.env` file:

```text
GENIUS_TOKEN=your_token
```

## Usage

Build discographies:

```powershell
python afro_discographies.py --file artists.txt
python afro_discographies.py --include-singles "Flavour"
```

Fetch lyrics:

```powershell
python lyrics_scraper.py
python lyrics_scraper.py "Burna Boy" "Wizkid"
python lyrics_scraper.py --file artists.txt
```

## Automation

The Windows scheduled task runs this script daily:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_lyrics_scraper.ps1
```

Logs are written to `logs/`.

## Project Layout

```text
.
|-- afro_discographies.py
|-- lyrics_scraper.py
|-- artists.txt
|-- discographies/
|-- lyrics/
|-- PROJECT_NOTES.md
|-- requirements.txt
|-- scripts/
`-- README.md
```

`lyrics/` is ignored by Git because it contains generated song lyric text.
