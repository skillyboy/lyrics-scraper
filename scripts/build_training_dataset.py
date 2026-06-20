#!/usr/bin/env python3
"""Build curated local training files from the lyrics catalog.

The generated files are intentionally written under data/, which is git-ignored.
Use this only with lyrics you have the right to process for model training.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CATALOG = ROOT / "catalog" / "song_index.csv"
DEFAULT_OUT = ROOT / "data" / "training"

INVALID_LYRIC_MARKERS = (
    "lyrics for this song have yet to be released",
    "lyrics not available",
    "coming soon",
    "embedshare urlcopyembedcopy",
)
EXCLUDED_REGIONS = {"Non-African/Review", "Unclassified"}
EXCLUDED_SCENES = {"non_african", "unknown", "genre"}

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def stable_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def is_valid_lyrics(text: str, min_chars: int, max_chars: int) -> tuple[bool, str]:
    text = normalize_text(text)
    if len(text) < min_chars:
        return False, "too_short"
    if len(text) > max_chars:
        return False, "too_long"
    lowered = text.lower()
    if any(marker in lowered for marker in INVALID_LYRIC_MARKERS):
        return False, "placeholder"
    if len(set(re.findall(r"\w+", lowered))) < 20:
        return False, "low_word_variety"
    return True, ""


def split_for_hash(key: str, val_ratio: float, test_ratio: float) -> str:
    bucket = int(stable_hash(key)[:8], 16) / 0xFFFFFFFF
    if bucket < test_ratio:
        return "test"
    if bucket < test_ratio + val_ratio:
        return "validation"
    return "train"


def read_catalog(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def keep_catalog_row(row: dict[str, str]) -> tuple[bool, str]:
    if row.get("Lyrics Status") != "saved":
        return False, "missing_lyrics"
    if row.get("Region") in EXCLUDED_REGIONS:
        return False, "excluded_region"
    if row.get("Scene") in EXCLUDED_SCENES:
        return False, "excluded_scene"
    if row.get("Confidence") == "low":
        return False, "low_confidence"
    lyric_path = ROOT / (row.get("Lyric Path") or "")
    if not lyric_path.exists():
        return False, "lyric_file_missing"
    return True, ""


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build local curated lyric training datasets.")
    parser.add_argument("--catalog", default=str(DEFAULT_CATALOG), help="catalog/song_index.csv path.")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Output directory under data/.")
    parser.add_argument("--min-chars", type=int, default=160, help="Minimum lyric characters.")
    parser.add_argument("--max-chars", type=int, default=30000, help="Maximum lyric characters.")
    parser.add_argument("--validation-ratio", type=float, default=0.08)
    parser.add_argument("--test-ratio", type=float, default=0.08)
    parser.add_argument("--seed", type=int, default=1337)
    args = parser.parse_args()

    catalog_path = Path(args.catalog)
    out_dir = Path(args.out)
    rows = read_catalog(catalog_path)
    random.seed(args.seed)

    manifest: list[dict[str, object]] = []
    rejects: list[dict[str, str]] = []
    seen_lyric_hashes: set[str] = set()

    for row in rows:
        keep, reason = keep_catalog_row(row)
        if not keep:
            rejects.append({
                "Artist": row.get("Artist", ""),
                "Song Title": row.get("Song Title", ""),
                "Reason": reason,
            })
            continue

        lyric_path = ROOT / row["Lyric Path"]
        text = normalize_text(lyric_path.read_text(encoding="utf-8", errors="replace"))
        valid, reason = is_valid_lyrics(text, args.min_chars, args.max_chars)
        if not valid:
            rejects.append({
                "Artist": row.get("Artist", ""),
                "Song Title": row.get("Song Title", ""),
                "Reason": reason,
            })
            continue

        lyric_hash = stable_hash(text)
        if lyric_hash in seen_lyric_hashes:
            rejects.append({
                "Artist": row.get("Artist", ""),
                "Song Title": row.get("Song Title", ""),
                "Reason": "duplicate_lyrics",
            })
            continue
        seen_lyric_hashes.add(lyric_hash)

        split = split_for_hash(f"{row['Artist']}\t{row['Song Title']}", args.validation_ratio, args.test_ratio)
        manifest.append({
            "Split": split,
            "Region": row.get("Region", ""),
            "Country": row.get("Country", ""),
            "CountryCode": row.get("CountryCode", ""),
            "Scene": row.get("Scene", ""),
            "Artist": row.get("Artist", ""),
            "Album": row.get("Album", ""),
            "Type": row.get("Type", ""),
            "Year": row.get("Year", ""),
            "Song Title": row.get("Song Title", ""),
            "Lyrics Source": row.get("Lyrics Source", ""),
            "Lyric Path": row.get("Lyric Path", ""),
            "Chars": len(text),
            "Words": len(re.findall(r"\w+", text)),
            "Lyric Hash": lyric_hash,
        })

    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_fields = [
        "Split", "Region", "Country", "CountryCode", "Scene", "Artist", "Album",
        "Type", "Year", "Song Title", "Lyrics Source", "Lyric Path", "Chars",
        "Words", "Lyric Hash",
    ]
    write_csv(out_dir / "manifest.csv", manifest_fields, manifest)
    write_csv(out_dir / "rejects.csv", ["Artist", "Song Title", "Reason"], rejects)

    with (out_dir / "lyrics_dataset.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for item in manifest:
            lyric_text = normalize_text((ROOT / str(item["Lyric Path"])).read_text(encoding="utf-8", errors="replace"))
            handle.write(json.dumps({
                "split": item["Split"],
                "artist": item["Artist"],
                "title": item["Song Title"],
                "album": item["Album"],
                "country": item["Country"],
                "region": item["Region"],
                "source": item["Lyrics Source"],
                "text": lyric_text,
            }, ensure_ascii=False) + "\n")

    split_counts = Counter(str(item["Split"]) for item in manifest)
    country_counts = Counter(str(item["Country"]) for item in manifest)
    reject_counts = Counter(row["Reason"] for row in rejects)
    report = [
        "# Training Dataset Report",
        "",
        "Generated from `catalog/song_index.csv`.",
        "",
        "Use only where you have appropriate rights or permission to process lyrics for model training.",
        "",
        f"- Accepted examples: {len(manifest)}",
        f"- Rejected rows: {len(rejects)}",
        f"- Unique lyric hashes: {len(seen_lyric_hashes)}",
        "",
        "## Splits",
        "",
    ]
    for split, count in sorted(split_counts.items()):
        report.append(f"- {split}: {count}")
    report.extend(["", "## Top Countries", ""])
    for country, count in country_counts.most_common(20):
        report.append(f"- {country}: {count}")
    report.extend(["", "## Reject Reasons", ""])
    for reason, count in reject_counts.most_common():
        report.append(f"- {reason}: {count}")
    (out_dir / "README.md").write_text("\n".join(report) + "\n", encoding="utf-8")

    print(f"Training dataset written to {out_dir.relative_to(ROOT)}")
    print(f"Accepted examples: {len(manifest)}")
    print(f"Rejected rows: {len(rejects)}")
    print(f"Splits: {dict(sorted(split_counts.items()))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
