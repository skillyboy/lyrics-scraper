#!/usr/bin/env python3
"""Fetch and save lyrics for every song in a discography CSV.

Reads song lists from  ./discographies/<Artist>.csv  (built by afro_discographies.py).
Fetches lyrics from Genius via the lyricsgenius library.
Saves one .txt file per song under  ./lyrics/<Artist>/.

SETUP (one time):
    pip install lyricsgenius
    Get a free Genius API token at https://genius.com/api-clients
      Windows:  set GENIUS_TOKEN=your_token_here
      Mac/Linux: export GENIUS_TOKEN=your_token_here

RUN:
    python lyrics_scraper.py                         # all artists in ./discographies/
    python lyrics_scraper.py "Burna Boy" "Wizkid"    # specific artists
    python lyrics_scraper.py --file artists.txt      # from a text file
    python lyrics_scraper.py --token YOUR_TOKEN "Asake"

AUTO-RESUME:
    Already-fetched songs are skipped automatically.
    Ctrl-C at any time and re-run — nothing is lost.

OUTPUT:
    lyrics/
        Burna_Boy/
            Ye.txt
            On_a_Spaceship.txt
            ...
        Wizkid/
            Essence.txt
            ...
        _NOT_FOUND.log   <- songs not on Genius
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys
import unicodedata
from pathlib import Path

try:
    import lyricsgenius
except ImportError:
    sys.exit(
        "lyricsgenius is not installed.\n"
        "Run:  pip install lyricsgenius"
    )

DISCOG_DIR = Path("discographies")
LYRICS_DIR = Path("lyrics")
NOT_FOUND_LOG = LYRICS_DIR / "_NOT_FOUND.log"
INVALID_LYRIC_MARKERS = (
    "lyrics for this song have yet to be released",
    "lyrics not available",
    "coming soon",
    "embedshare urlcopyembedcopy",
)

# Titles that are certainly instrumental / have no lyrics worth fetching
_SKIP_RE = re.compile(
    r"(^|\b)(intro|outro|interlude|skit|instrumental|prelude|segue)(\b|[:\-.])",
    re.IGNORECASE,
)


# ── helpers ────────────────────────────────────────────────────────────────────

def safe_filename(name: str) -> str:
    """Turn any string into a safe cross-platform filename."""
    name = unicodedata.normalize("NFKD", name)
    name = re.sub(r"[^\w\- ]", "", name).strip()
    name = re.sub(r"\s+", "_", name)
    return name or "unknown"


def strip_features(title: str) -> str:
    """Remove feat/ft clauses and parenthetical notes for a cleaner Genius search."""
    title = re.sub(r"\s*(ft\.?|feat\.?|featuring)\s+[^)\]]+", "", title, flags=re.I)
    title = re.sub(r"\s*\(.*?\)", "", title)
    title = re.sub(r"\s*\[.*?\]", "", title)
    return title.strip()


def is_valid_lyrics(text: str | None) -> bool:
    """Return True when Genius returned usable lyric text, not a placeholder."""
    if not text:
        return False
    stripped = text.strip()
    if len(stripped) < 120:
        return False
    lowered = stripped.lower()
    return not any(marker in lowered for marker in INVALID_LYRIC_MARKERS)


# ── CSV loading ────────────────────────────────────────────────────────────────

def find_artist_csv(artist_name: str) -> Path | None:
    """Locate the discography CSV for the given artist name."""
    if not DISCOG_DIR.exists():
        return None
    safe = safe_filename(artist_name).lower()
    for p in DISCOG_DIR.glob("*.csv"):
        if p.stem.lower() == safe:
            return p
    # secondary: match by the Artist column in the first data row
    for p in DISCOG_DIR.glob("*.csv"):
        try:
            with p.open(encoding="utf-8") as f:
                row = next(csv.DictReader(f), None)
            if row and row.get("Artist", "").strip().lower() == artist_name.lower():
                return p
        except Exception:
            pass
    return None


def load_songs(artist_name: str) -> list[dict]:
    """Return the song list for an artist from their discography CSV."""
    p = find_artist_csv(artist_name)
    if not p:
        print(
            f"  !! No discography CSV found for '{artist_name}'.\n"
            f"     Run afro_discographies.py first, then retry.",
            flush=True,
        )
        return []
    with p.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    print(f"  {len(rows)} songs loaded from {p.name}", flush=True)
    return rows


# ── lyrics fetch ───────────────────────────────────────────────────────────────

def fetch_lyrics(genius: lyricsgenius.Genius, artist: str, title: str) -> str | None:
    try:
        song = genius.search_song(strip_features(title), artist)
        return song.lyrics if song else None
    except Exception as exc:
        print(f"    error: {exc}", flush=True)
        return None


# ── per-artist processing ──────────────────────────────────────────────────────

def process_artist(genius: lyricsgenius.Genius, artist_name: str) -> None:
    songs = load_songs(artist_name)
    if not songs:
        return

    out_dir = LYRICS_DIR / safe_filename(artist_name)
    out_dir.mkdir(parents=True, exist_ok=True)

    eligible = [
        row for row in songs
        if row.get("Song Title", "").strip()
        and not _SKIP_RE.search(row["Song Title"].strip())
    ]

    total   = len(eligible)
    saved   = 0
    skipped = 0
    missing = 0

    for idx, row in enumerate(eligible, 1):
        title = row["Song Title"].strip()
        lyric_file = out_dir / f"{safe_filename(title)}.txt"

        if lyric_file.exists() and is_valid_lyrics(lyric_file.read_text(encoding="utf-8")):
            skipped += 1
            continue
        if lyric_file.exists():
            lyric_file.unlink()

        print(f"  [{idx}/{total}] {title} ...", end=" ", flush=True)
        lyrics = fetch_lyrics(genius, artist_name, title)

        if is_valid_lyrics(lyrics):
            lyric_file.write_text(lyrics, encoding="utf-8")
            print("saved", flush=True)
            saved += 1
        else:
            print("not found", flush=True)
            missing += 1
            with NOT_FOUND_LOG.open("a", encoding="utf-8") as log:
                log.write(f"{artist_name}\t{title}\n")

    print(
        f"  Result: {saved} saved, {missing} not found, "
        f"{skipped} already done  ({total} eligible songs)",
        flush=True,
    )


# ── entry point ────────────────────────────────────────────────────────────────

def build_genius(token: str) -> lyricsgenius.Genius:
    return lyricsgenius.Genius(
        token,
        remove_section_headers=True,
        skip_non_songs=True,
        excluded_terms=["(Remix)", "(Live)", "(Acoustic)"],
        retries=3,
    )


def all_artists_from_discographies() -> list[str]:
    """Return one artist name per CSV found in ./discographies/."""
    names: list[str] = []
    for p in sorted(DISCOG_DIR.glob("*.csv")):
        if p.name.startswith("_"):
            continue
        try:
            with p.open(encoding="utf-8") as f:
                first = next(csv.DictReader(f), None)
            if first and first.get("Artist"):
                names.append(first["Artist"].strip())
        except Exception:
            pass
    return names


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Scrape Genius lyrics for all songs in a discography CSV."
    )
    ap.add_argument("artists", nargs="*", metavar="ARTIST",
                    help="Artist name(s) to process (default: all in discographies/)")
    ap.add_argument("--file", metavar="PATH",
                    help="Text file with one artist name per line")
    ap.add_argument("--token", metavar="TOKEN",
                    help="Genius API token (or set GENIUS_TOKEN env var)")
    ap.add_argument("--discog-dir", default="discographies", metavar="DIR",
                    help="Folder containing discography CSVs (default: discographies)")
    ap.add_argument("--out", default="lyrics", metavar="DIR",
                    help="Output folder for lyrics (default: lyrics)")
    args = ap.parse_args()

    global DISCOG_DIR, LYRICS_DIR, NOT_FOUND_LOG
    DISCOG_DIR    = Path(args.discog_dir)
    LYRICS_DIR    = Path(args.out)
    NOT_FOUND_LOG = LYRICS_DIR / "_NOT_FOUND.log"

    token = args.token or os.environ.get("GENIUS_TOKEN", "")
    if not token:
        sys.exit(
            "\nGenius API token required.\n"
            "  1. Sign up (free) at  https://genius.com/api-clients\n"
            "  2. Create a new API client — the 'Client Access Token' is what you need.\n"
            "  3. Provide it one of these ways:\n"
            "       Windows:   set GENIUS_TOKEN=your_token_here\n"
            "       Mac/Linux: export GENIUS_TOKEN=your_token_here\n"
            "       CLI flag:  python lyrics_scraper.py --token YOUR_TOKEN\n"
        )

    if args.file:
        names = [
            l.strip()
            for l in Path(args.file).read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.startswith("#")
        ]
    elif args.artists:
        names = args.artists
    else:
        if not DISCOG_DIR.exists():
            sys.exit(
                f"No '{DISCOG_DIR}' folder found. "
                "Run afro_discographies.py first."
            )
        names = all_artists_from_discographies()
        if not names:
            sys.exit(f"No artist CSVs found in {DISCOG_DIR}/")
        print(f"Found {len(names)} artists in {DISCOG_DIR}/", flush=True)

    LYRICS_DIR.mkdir(exist_ok=True)
    genius = build_genius(token)

    for name in names:
        print(f"\n{'='*55}", flush=True)
        print(f"Artist: {name}", flush=True)
        print(f"{'='*55}", flush=True)
        try:
            process_artist(genius, name)
        except KeyboardInterrupt:
            print(
                "\n\nInterrupted. Progress is saved — re-run the same command to resume.",
                flush=True,
            )
            sys.exit(0)
        except Exception as exc:
            print(f"  !! Unexpected error: {exc}", file=sys.stderr, flush=True)

    print(f"\nFinished. Lyrics saved in ./{LYRICS_DIR}/", flush=True)
    if NOT_FOUND_LOG.exists():
        count = sum(1 for _ in NOT_FOUND_LOG.open(encoding="utf-8"))
        print(f"Songs not found on Genius: {count}  (see {NOT_FOUND_LOG})", flush=True)


if __name__ == "__main__":
    main()
