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

The Python scripts also read this `.env` file automatically.

## Usage

Run the full pipeline once for every known artist and song:

```powershell
python scripts/run_pipeline.py --once
```

Run it once without discovering new artists first:

```powershell
python scripts/run_pipeline.py --once --skip-discovery
```

Keep discovering artists and scraping lyrics continuously:

```powershell
python scripts/run_pipeline.py
```

Check progress:

```powershell
python scripts/lyrics_status.py
```

Analyze logs for repeated misses/errors:

```powershell
python scripts/analyze_logs.py
```

This writes `logs/self_improvement_report.md`. The forever pipeline also refreshes
that report after each pass. Normal passes skip source-set misses already listed in
`lyrics/_MISSES.csv`; every 12th pass retries those known misses in case a source
has better data later.

Build the country catalog and mind map:

```powershell
python scripts/build_catalog.py
```

The generated catalog is written to `catalog/`:

- `catalog/mindmap.md` is a readable region -> country -> artist map.
- `catalog/mindmap.mmd` is Mermaid mind-map source.
- `catalog/country_index.csv` summarizes totals by country.
- `catalog/artist_index.csv` summarizes totals by artist.
- `catalog/song_index.csv` has every song with country, artist, album, and lyric status.
- `catalog/countries/<Country>/` contains per-country artist and song indexes.

Country classification lives in `metadata/artist_countries.csv`. When discovery finds
new artists that are not mapped yet, `scripts/build_catalog.py` lists them in
`catalog/unclassified_artists.csv` so they can be reviewed later.

Build discographies only:

```powershell
python scripts/discover_artists.py --max-new 10
python afro_discographies.py --file artists.txt --include-singles
python afro_discographies.py --file artists.txt --include-singles --refresh  # force rebuild
```

Fetch lyrics only:

```powershell
python lyrics_scraper.py
python lyrics_scraper.py "Burna Boy" "Wizkid"
python lyrics_scraper.py --file artists.txt
python lyrics_scraper.py --sources genius,lrclib,lyricsovh "Akwaboah"
```

Lyrics source order defaults to `genius,lrclib,lyricsovh`. Saved source metadata is
written to `lyrics/_SOURCES.csv`, and full-source misses are tracked in
`lyrics/_MISSES.csv` so old Genius-only misses can be retried through newer sources.

`artists.txt` is the source of truth for who "all artists" means. Add names there,
or let `scripts/discover_artists.py` append likely African artists from Deezer.
Generated lyrics are saved under `lyrics/` and ignored by Git.

## Automation

### GitHub Actions

The online cron runs through GitHub Actions every 6 hours. Each run loops for up
to 330 minutes, saves the generated `lyrics/` directory in the Actions cache, and
the next scheduled run resumes from that cache.

Before it can fetch lyrics, add this repository secret on GitHub:

```text
GENIUS_TOKEN
```

You can also run it manually from the repository's **Actions** tab using the
`Lyrics Scraper` workflow.

The workflow discovers new likely top African artists from Deezer search,
refreshes `artists.txt` and `discographies/`, keeps retrying lyric fetches until
all eligible songs have lyric files or the CI time budget expires, and commits
artist/CSV changes back to `main`. Generated `lyrics/` output is ignored by Git,
cached between CI runs, and uploaded as a 30-day workflow artifact.

### Local Windows Runner

For local scheduled runs, this script is available:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_lyrics_scraper.ps1
```

Logs are written to `logs/`.

## Data Engineering

Generated lyric files stay in `lyrics/`, while reviewed catalog indexes live in
`catalog/`. The catalog excludes known false-positive discoveries listed in
`metadata/excluded_artists.csv`.

Build the reviewed catalog:

```powershell
python scripts/build_catalog.py
```

Build local training files:

```powershell
python scripts/build_training_dataset.py
```

Training outputs are written to `data/training/` and ignored by Git. Use them
only where you have the rights or permission to process the lyrics for model
training.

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
