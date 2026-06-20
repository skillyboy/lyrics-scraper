#!/usr/bin/env python3
"""Continuous pipeline: discover artists → build discographies → scrape lyrics, forever.

Each pass:
  1. Discover new artists from Deezer (genre queries + seed list) and append to artists.txt
  2. Build/refresh discography CSVs for any new artists
  3. Scrape lyrics for all unsaved songs
  4. Rebuild country catalog indexes and mind maps
  5. Analyze logs for recurring misses/errors
  6. Report progress; sleep and repeat

Run:
    python scripts/run_pipeline.py
    python scripts/run_pipeline.py --max-new 25 --min-fans 3000
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable
LOG_DIR = ROOT / "logs"
PID_FILE = LOG_DIR / "lyrics-scraper.pid"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def load_env_file(path: Path = ROOT / ".env") -> None:
    """Load simple KEY=VALUE entries without requiring python-dotenv."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip().strip('"').strip("'")
        if name and name not in os.environ:
            os.environ[name] = value


def run(cmd: list[str], label: str) -> int:
    print(f"\n{'='*60}", flush=True)
    print(f"  {label}", flush=True)
    print(f"{'='*60}", flush=True)
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    result = subprocess.run(cmd, cwd=ROOT, env=env)
    return result.returncode


def lyrics_remaining() -> int:
    result = subprocess.run(
        [PYTHON, "scripts/lyrics_status.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    for line in (result.stdout + result.stderr).splitlines():
        if "remaining" in line:
            try:
                return int(line.split(";")[1].split()[0])
            except Exception:
                pass
    return -1


def write_pid_file() -> None:
    LOG_DIR.mkdir(exist_ok=True)
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")


def remove_pid_file() -> None:
    try:
        if PID_FILE.exists() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
            PID_FILE.unlink()
    except OSError:
        pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true",
                    help="Run one full pass, print status, then exit")
    ap.add_argument("--skip-discovery", action="store_true",
                    help="Do not discover new artists before building/scraping")
    ap.add_argument("--fail-if-incomplete", action="store_true",
                    help="With --once, exit 1 when known songs are still missing")
    ap.add_argument("--max-new", type=int, default=25,
                    help="Max new artists to add per discovery pass (default: 25)")
    ap.add_argument("--min-fans", type=int, default=3000,
                    help="Min Deezer fan count to qualify an artist (default: 3000)")
    ap.add_argument("--sleep", type=int, default=300,
                    help="Seconds to sleep between full passes when complete (default: 300)")
    ap.add_argument("--sleep-when-incomplete", type=int, default=300,
                    help="Seconds to sleep between passes when lyrics are still missing (default: 300)")
    ap.add_argument("--retry-known-not-found-every", type=int, default=12,
                    help="Retry songs in _NOT_FOUND.log every N passes; other passes skip them (default: 12)")
    args = ap.parse_args()
    load_env_file()

    pass_num = 0
    while True:
        pass_num += 1
        print(f"\n{'#'*60}", flush=True)
        print(f"  PIPELINE PASS {pass_num}  —  {time.strftime('%Y-%m-%d %H:%M:%S')}", flush=True)
        print(f"{'#'*60}", flush=True)
        failed = False

        # Step 1 — discover new artists
        if args.skip_discovery:
            print("\nStep 1: Artist discovery skipped", flush=True)
        else:
            failed = run(
                [PYTHON, "scripts/discover_artists.py",
                 "--max-new", str(args.max_new),
                 "--min-fans", str(args.min_fans)],
                "Step 1: Artist discovery",
            ) != 0 or failed

        # Step 2 — build discographies for any newly added artists
        failed = run(
            [PYTHON, "afro_discographies.py",
             "--file", "artists.txt",
             "--include-singles"],
            "Step 2: Build / refresh discographies",
        ) != 0 or failed

        # Step 3 — scrape lyrics
        lyrics_cmd = [PYTHON, "lyrics_scraper.py"]
        if args.retry_known_not_found_every > 0 and pass_num % args.retry_known_not_found_every != 0:
            lyrics_cmd.append("--skip-known-not-found")
        failed = run(
            lyrics_cmd,
            "Step 3: Scrape lyrics",
        ) != 0 or failed

        # Step 4 — rebuild country catalog / mind map
        failed = run(
            [PYTHON, "scripts/build_catalog.py"],
            "Step 4: Build country catalog / mind map",
        ) != 0 or failed

        # Step 5 — analyze logs for recurring misses/errors
        failed = run(
            [PYTHON, "scripts/analyze_logs.py"],
            "Step 5: Analyze scraper logs",
        ) != 0 or failed

        # Step 6 — report
        remaining = lyrics_remaining()
        print(f"\nPass {pass_num} complete. Remaining unsaved: {remaining}", flush=True)
        if failed:
            print("One or more pipeline steps failed.", flush=True)

        if args.once:
            if failed or (args.fail_if_incomplete and remaining != 0):
                sys.exit(1)
            return

        if failed:
            print("Progress is preserved. Retrying in 60s.", flush=True)
            time.sleep(60)
            continue

        if remaining == 0:
            print("All lyrics saved! Sleeping before next discovery pass.", flush=True)
            time.sleep(args.sleep)
        elif remaining < 0:
            print("Could not read status. Retrying in 60s.", flush=True)
            time.sleep(60)
        else:
            print(
                f"{remaining} songs still missing — sleeping {args.sleep_when_incomplete}s before the next pass.",
                flush=True,
            )
            time.sleep(args.sleep_when_incomplete)


if __name__ == "__main__":
    write_pid_file()
    try:
        main()
    finally:
        remove_pid_file()
