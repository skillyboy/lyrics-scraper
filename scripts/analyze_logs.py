#!/usr/bin/env python3
"""Summarize scraper logs for tuning discovery and lyric search behavior."""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG_DIR = ROOT / "logs"
DEFAULT_OUT = DEFAULT_LOG_DIR / "self_improvement_report.md"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ARTIST_RE = re.compile(r"^Artist:\s+(.+?)\s*$")
NOT_FOUND_RE = re.compile(r"^\s+\[\d+/\d+\]\s+(.+?)\s+\.\.\.\s+not found\s*$", re.I)
ERROR_RE = re.compile(r"(traceback|unexpected error|unicodeencodeerror|read timed out|connection|429|quota|failed)", re.I)


def analyze_logs(log_dir: Path) -> tuple[list[str], Counter[str], Counter[str], dict[str, Counter[str]]]:
    errors: list[str] = []
    missing_by_artist: Counter[str] = Counter()
    missing_titles: Counter[str] = Counter()
    titles_by_artist: dict[str, Counter[str]] = defaultdict(Counter)

    current_artist = "Unknown"
    for log_path in sorted(log_dir.glob("*.log")):
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue

        for line_number, line in enumerate(lines, 1):
            artist_match = ARTIST_RE.search(line)
            if artist_match:
                current_artist = artist_match.group(1).strip()
                continue

            not_found_match = NOT_FOUND_RE.search(line)
            if not_found_match:
                title = not_found_match.group(1).strip()
                missing_by_artist[current_artist] += 1
                missing_titles[title] += 1
                titles_by_artist[current_artist][title] += 1
                continue

            if ERROR_RE.search(line):
                errors.append(f"{log_path.name}:{line_number}: {line.strip()}")

    return errors, missing_by_artist, missing_titles, titles_by_artist


def render_report(
    errors: list[str],
    missing_by_artist: Counter[str],
    missing_titles: Counter[str],
    titles_by_artist: dict[str, Counter[str]],
) -> str:
    lines = [
        "# Scraper Log Self-Improvement Report",
        "",
        "## Summary",
        "",
        f"- Artists with not-found entries: {len(missing_by_artist)}",
        f"- Total not-found log hits: {sum(missing_by_artist.values())}",
        f"- Error/warning lines: {len(errors)}",
        "",
        "## Top Artists By Not-Found Hits",
        "",
    ]
    for artist, count in missing_by_artist.most_common(25):
        lines.append(f"- {artist}: {count}")

    lines.extend(["", "## Top Repeated Not-Found Titles", ""])
    for title, count in missing_titles.most_common(25):
        lines.append(f"- {title}: {count}")

    lines.extend(["", "## Recent Error/Warning Lines", ""])
    for error in errors[-50:]:
        lines.append(f"- `{error}`")
    if not errors:
        lines.append("- None found.")

    lines.extend(["", "## Artist Samples", ""])
    for artist, _count in missing_by_artist.most_common(15):
        sample_titles = ", ".join(title for title, _ in titles_by_artist[artist].most_common(8))
        lines.append(f"- {artist}: {sample_titles}")

    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze scraper logs for recurring issues.")
    parser.add_argument("--log-dir", default=str(DEFAULT_LOG_DIR))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args()

    log_dir = Path(args.log_dir)
    out = Path(args.out)
    errors, missing_by_artist, missing_titles, titles_by_artist = analyze_logs(log_dir)
    report = render_report(errors, missing_by_artist, missing_titles, titles_by_artist)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")

    print(f"Report written to {out}")
    print(f"Artists with not-found entries: {len(missing_by_artist)}")
    print(f"Total not-found log hits: {sum(missing_by_artist.values())}")
    print(f"Error/warning lines: {len(errors)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
