#!/usr/bin/env python3
"""Report lyric scraping progress from discography CSVs and lyric files."""

from __future__ import annotations

import argparse
import csv
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EXCLUSIONS = ROOT / "metadata" / "excluded_artists.csv"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SKIP_RE = re.compile(
    r"(^|\b)(intro|outro|interlude|skit|instrumental|prelude|segue)(\b|[:\-.])",
    re.IGNORECASE,
)
INVALID_LYRIC_MARKERS = (
    "lyrics for this song have yet to be released",
    "lyrics not available",
    "coming soon",
    "embedshare urlcopyembedcopy",
)
MAX_FULL_VALIDATION_READ_BYTES = 64 * 1024
VALIDATION_SAMPLE_BYTES = 8 * 1024


def safe_filename(name: str) -> str:
    name = unicodedata.normalize("NFKD", name)
    name = re.sub(r"[^\w\- ]", "", name).strip()
    name = re.sub(r"\s+", "_", name)
    return name or "unknown"


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.lower())
    return re.sub(r"[^a-z0-9]", "", value)


def load_exclusions(path: Path) -> set[str]:
    if not path.exists():
        return set()
    excluded: set[str] = set()
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            artist = (row.get("Artist") or "").strip()
            if artist:
                excluded.add(normalize(artist))
    return excluded


def artist_name_from_csv(csv_path: Path) -> str:
    with csv_path.open(encoding="utf-8") as handle:
        first = next(csv.DictReader(handle), None)
    return (first or {}).get("Artist", "").strip() or csv_path.stem.replace("_", " ")


def read_validation_text(path: Path) -> str:
    size = path.stat().st_size
    if size <= MAX_FULL_VALIDATION_READ_BYTES:
        return path.read_text(encoding="utf-8", errors="replace")

    with path.open("rb") as handle:
        head = handle.read(VALIDATION_SAMPLE_BYTES)
        handle.seek(max(0, size - VALIDATION_SAMPLE_BYTES))
        tail = handle.read(VALIDATION_SAMPLE_BYTES)
    return (head + b"\n" + tail).decode("utf-8", errors="replace")


def is_valid_lyrics(path: Path) -> bool:
    if not path.exists() or path.stat().st_size < 120:
        return False
    text = read_validation_text(path).strip()
    if len(text) < 120:
        return False
    lowered = text.lower()
    return not any(marker in lowered for marker in INVALID_LYRIC_MARKERS)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--discog-dir", default="discographies")
    parser.add_argument("--lyrics-dir", default="lyrics")
    parser.add_argument("--exclusions", default=str(DEFAULT_EXCLUSIONS))
    parser.add_argument("--fail-if-incomplete", action="store_true")
    args = parser.parse_args()

    discog_dir = Path(args.discog_dir)
    lyrics_dir = Path(args.lyrics_dir)
    exclusions = load_exclusions(Path(args.exclusions))
    total = 0
    saved = 0
    missing: list[str] = []

    for csv_path in sorted(discog_dir.glob("*.csv")):
        if csv_path.name.startswith("_"):
            continue

        artist = artist_name_from_csv(csv_path)
        if normalize(artist) in exclusions:
            continue
        artist_dir = lyrics_dir / safe_filename(artist)
        with csv_path.open(encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                title = row.get("Song Title", "").strip()
                if not title or SKIP_RE.search(title):
                    continue

                total += 1
                lyric_path = artist_dir / f"{safe_filename(title)}.txt"
                if is_valid_lyrics(lyric_path):
                    saved += 1
                else:
                    missing.append(f"{artist}\t{title}")

    remaining = total - saved
    print(f"Lyrics progress: {saved}/{total} saved; {remaining} remaining.")
    if missing:
        print("Next missing songs:")
        for item in missing[:25]:
            print(f"  {item}")

    if args.fail_if_incomplete and remaining:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
