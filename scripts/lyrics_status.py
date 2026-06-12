#!/usr/bin/env python3
"""Report lyric scraping progress from discography CSVs and lyric files."""

from __future__ import annotations

import argparse
import csv
import re
import sys
import unicodedata
from pathlib import Path

SKIP_RE = re.compile(
    r"^\s*(intro|outro|interlude|skit|instrumental|prelude|segue)\s*[:\-]?\s*$",
    re.IGNORECASE,
)


def safe_filename(name: str) -> str:
    name = unicodedata.normalize("NFKD", name)
    name = re.sub(r"[^\w\- ]", "", name).strip()
    name = re.sub(r"\s+", "_", name)
    return name or "unknown"


def artist_name_from_csv(csv_path: Path) -> str:
    with csv_path.open(encoding="utf-8") as handle:
        first = next(csv.DictReader(handle), None)
    return (first or {}).get("Artist", "").strip() or csv_path.stem.replace("_", " ")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--discog-dir", default="discographies")
    parser.add_argument("--lyrics-dir", default="lyrics")
    parser.add_argument("--fail-if-incomplete", action="store_true")
    args = parser.parse_args()

    discog_dir = Path(args.discog_dir)
    lyrics_dir = Path(args.lyrics_dir)
    total = 0
    saved = 0
    missing: list[str] = []

    for csv_path in sorted(discog_dir.glob("*.csv")):
        if csv_path.name.startswith("_"):
            continue

        artist = artist_name_from_csv(csv_path)
        artist_dir = lyrics_dir / safe_filename(artist)
        with csv_path.open(encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                title = row.get("Song Title", "").strip()
                if not title or SKIP_RE.match(title):
                    continue

                total += 1
                lyric_path = artist_dir / f"{safe_filename(title)}.txt"
                if lyric_path.exists() and lyric_path.stat().st_size > 0:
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
