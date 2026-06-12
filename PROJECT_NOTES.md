# African Artists — Discography & Lyrics Scraper

Two-stage pipeline that builds song catalogs for African artists, then fetches the
actual lyrics for every song. Input is artist names; output is per-artist CSVs and
per-song lyric text files.

## Pipeline

```
artists.txt ──▶ afro_discographies.py ──▶ discographies/<Artist>.csv ──▶ lyrics_scraper.py ──▶ lyrics/<Artist>/<Song>.txt
              (Deezer API, no key)        (album/year/track/title/link)   (Genius API, needs token)
```

1. **`afro_discographies.py`** — for each artist, queries the free Deezer public API
   (no key, no auth) and writes one CSV per artist into `discographies/`, plus a
   combined `_ALL_ARTISTS.csv`. Columns: Artist, Album, Type, Year, Track #, Song
   Title, Lyrics Search Link.
2. **`lyrics_scraper.py`** — reads each `discographies/<Artist>.csv`, searches Genius
   (via the `lyricsgenius` library) for every song, and saves the lyrics as
   `lyrics/<Artist>/<Song_Title>.txt`. Songs Genius can't find are logged to
   `lyrics/_NOT_FOUND.log`.

Both stages **auto-resume**: anything already written is skipped, so a crash or Ctrl-C
costs nothing — just re-run the same command.

## Environment

- Python **3.11** is the interpreter on PATH (`python`). Note: a separate 3.12 also
  exists; always install with `python -m pip install ...` so packages land in 3.11.
- Deps: `requests` (stage 1), `lyricsgenius` (stage 2) — both installed.
- Genius API token required for stage 2. Set via `$env:GENIUS_TOKEN` or `--token`.
  Free token from https://genius.com/api-clients (use `http://localhost` for the
  required website URL field).
- `lyricsgenius.Genius()` in the installed version does **not** accept a `verbose`
  kwarg — do not re-add it.

## Run

```powershell
cd C:\Users\pc\Downloads\files

# Stage 1 — build all discography CSVs
python afro_discographies.py --file african_discographies_builder\artists.txt
python afro_discographies.py --include-singles "Flavour"   # singles-only artists

# Stage 2 — fetch lyrics for every CSV
$env:GENIUS_TOKEN = "your_token"
python lyrics_scraper.py                       # all artists
python lyrics_scraper.py "Burna Boy" "Wizkid"  # specific artists
```

## Status

_Last updated: 2026-06-12_

- **Stage 1 — COMPLETE.** 35 artists, **3,698 songs** in `discographies/`.
  - Flavour returned no albums (Deezer types his releases as singles); re-ran with
    `--include-singles` → 11 songs. Thin for Flavour N'abania — the Deezer match may
    be a different artist; verify if he matters.
- **Stage 2 — RUNNING 24/7 in GitHub Actions** (`.github/workflows/lyrics-scraper.yml`).
  - Cron fires at 00:00/06:00/12:00/18:00 UTC; each run scrapes for up to 5.5 h,
    resumes from the `lyrics/` cache, and uploads the lyrics as a run artifact.
  - Also triggers on every push to `main` and manually via "Run workflow".
  - Requires the `GENIUS_TOKEN` repository secret (set 2026-06-12).
  - Repo made public on 2026-06-12 so Actions minutes are free/unlimited.

## Gotchas

- Deezer name collisions exist (e.g. Rema Nigeria vs Rema Namakula). The stage-1
  script prints a `matched:` line per artist — sanity-check it. Hardcode a Deezer
  artist ID if a match is wrong.
- Skits, intros, outros, interludes are intentionally skipped or won't be found on
  Genius — expected, not an error.
- Non-ASCII artist names (e.g. Angélique Kidjo) may show mojibake in the Windows
  console but are written correctly UTF-8 to disk.
