#!/usr/bin/env python3
"""Fetch and save lyrics for every song in a discography CSV.

Reads song lists from  ./discographies/<Artist>.csv  (built by afro_discographies.py).
Fetches lyrics from Genius first, then LRCLIB and lyrics.ovh fallbacks.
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
    python lyrics_scraper.py --sources lrclib,lyricsovh "Akwaboah"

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
        _NOT_FOUND.log   <- legacy/human-readable misses
        _MISSES.csv      <- source-set misses
        _SOURCES.csv     <- saved lyric source metadata
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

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
MISS_LOG = LYRICS_DIR / "_MISSES.csv"
SOURCES_LOG = LYRICS_DIR / "_SOURCES.csv"
DEFAULT_SOURCES = ("genius", "lrclib", "lyricsovh")
INVALID_LYRIC_MARKERS = (
    "lyrics for this song have yet to be released",
    "lyrics not available",
    "coming soon",
    "embedshare urlcopyembedcopy",
)
MAX_FULL_VALIDATION_READ_BYTES = 64 * 1024
VALIDATION_SAMPLE_BYTES = 8 * 1024
_NOT_FOUND_CACHE: set[str] | None = None
_MISS_CACHE: set[str] | None = None
_SOURCE_CACHE: set[str] | None = None
HTTP_SESSION = requests.Session()
HTTP_SESSION.headers["User-Agent"] = "lyrics-scraper/2.0"


@dataclass(frozen=True)
class LyricsResult:
    text: str
    source: str
    query: str
    url: str = ""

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
    title = re.sub(r"\s*(prod\.?|produced by)\s+[^)\]]+", "", title, flags=re.I)
    title = re.sub(r"\s*\(.*?\)", "", title)
    title = re.sub(r"\s*\[.*?\]", "", title)
    return title.strip()


def clean_search_title(title: str, *, strip_versions: bool) -> str:
    """Normalize a Deezer title into a cleaner Genius search title."""
    cleaned = title.replace("{", "(").replace("}", ")")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"\s*(ft\.?|feat\.?|featuring|with)\s+[^)\]]+", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s*\((?:feat\.?|ft\.?|featuring|with|prod\.?|produced by)[^)]+\)", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s*\[(?:feat\.?|ft\.?|featuring|with|prod\.?|produced by)[^\]]+\]", "", cleaned, flags=re.I)

    if strip_versions:
        version_words = (
            "remix", "refix", "live", "acoustic", "extended mix", "radio edit",
            "edit", "version", "sped up", "speed up", "speedup", "slowed",
            "instrumental", "drums", "dj mix",
        )
        version_re = "|".join(re.escape(word) for word in version_words)
        cleaned = re.sub(rf"\s*[-–—:]\s*(?:{version_re}).*$", "", cleaned, flags=re.I)
        cleaned = re.sub(rf"\s*\((?:[^)]*(?:{version_re})[^)]*)\)", "", cleaned, flags=re.I)
        cleaned = re.sub(rf"\s*\[(?:[^\]]*(?:{version_re})[^\]]*)\]", "", cleaned, flags=re.I)

    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—:;")
    return cleaned.strip()


def search_title_variants(title: str) -> list[str]:
    """Return ordered search title variants learned from repeated not-found logs."""
    variants = [
        clean_search_title(title, strip_versions=False),
        clean_search_title(title, strip_versions=True),
        strip_features(title),
    ]
    out: list[str] = []
    seen: set[str] = set()
    for variant in variants:
        key = variant.casefold()
        if variant and key not in seen:
            out.append(variant)
            seen.add(key)
    return out


def strip_lrc_timestamps(text: str) -> str:
    """Convert synced LRC lines to plain lyrics."""
    lines = []
    for line in text.splitlines():
        plain = re.sub(r"^(?:\[\d{1,2}:\d{2}(?:\.\d+)?\])+\s*", "", line).strip()
        if plain:
            lines.append(plain)
    return "\n".join(lines)


def clean_provider_lyrics(text: str | None) -> str | None:
    """Normalize provider lyric text before validation/saving."""
    if not text:
        return None
    text = strip_lrc_timestamps(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text or None


def is_valid_lyrics(text: str | None) -> bool:
    """Return True when Genius returned usable lyric text, not a placeholder."""
    if not text:
        return False
    stripped = text.strip()
    if len(stripped) < 120:
        return False
    lowered = stripped.lower()
    return not any(marker in lowered for marker in INVALID_LYRIC_MARKERS)


def load_source_cache() -> set[str]:
    """Load source-log keys once."""
    global _SOURCE_CACHE
    if _SOURCE_CACHE is None:
        if SOURCES_LOG.exists():
            with SOURCES_LOG.open(encoding="utf-8", newline="") as handle:
                _SOURCE_CACHE = {
                    (row.get("Key") or "").strip()
                    for row in csv.DictReader(handle)
                    if (row.get("Key") or "").strip()
                }
        else:
            _SOURCE_CACHE = set()
    return _SOURCE_CACHE


def log_source(artist: str, title: str, result: LyricsResult, path: Path) -> None:
    """Record which provider supplied a saved lyric file."""
    key = f"{artist}\t{title}"
    cache = load_source_cache()
    if key in cache:
        return

    SOURCES_LOG.parent.mkdir(exist_ok=True)
    exists = SOURCES_LOG.exists()
    with SOURCES_LOG.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["Key", "Artist", "Song Title", "Source", "Query", "URL", "Lyric Path"],
        )
        if not exists:
            writer.writeheader()
        writer.writerow({
            "Key": key,
            "Artist": artist,
            "Song Title": title,
            "Source": result.source,
            "Query": result.query,
            "URL": result.url,
            "Lyric Path": str(path),
        })
    cache.add(key)


def read_validation_text(path: Path) -> str:
    """Read enough of a saved lyric file to validate it without loading huge files."""
    size = path.stat().st_size
    if size <= MAX_FULL_VALIDATION_READ_BYTES:
        return path.read_text(encoding="utf-8", errors="replace")

    with path.open("rb") as handle:
        head = handle.read(VALIDATION_SAMPLE_BYTES)
        handle.seek(max(0, size - VALIDATION_SAMPLE_BYTES))
        tail = handle.read(VALIDATION_SAMPLE_BYTES)
    return (head + b"\n" + tail).decode("utf-8", errors="replace")


def is_valid_lyrics_file(path: Path) -> bool:
    """Return True when an existing lyric file appears usable."""
    if not path.exists() or path.stat().st_size < 120:
        return False
    return is_valid_lyrics(read_validation_text(path))


def load_not_found_cache() -> set[str]:
    """Load not-found keys once."""
    global _NOT_FOUND_CACHE
    if _NOT_FOUND_CACHE is None:
        if NOT_FOUND_LOG.exists():
            _NOT_FOUND_CACHE = {
                line.strip()
                for line in NOT_FOUND_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
                if line.strip()
            }
        else:
            _NOT_FOUND_CACHE = set()
    return _NOT_FOUND_CACHE


def not_found_key(artist: str, title: str, sources: tuple[str, ...]) -> str:
    return f"{artist}\t{title}\tsources={'+'.join(sources)}"


def log_not_found(artist: str, title: str, sources: tuple[str, ...]) -> None:
    """Append a not-found row once, even across repeated resumable runs."""
    key = not_found_key(artist, title, sources)
    cache = load_not_found_cache()

    if key in cache:
        return

    NOT_FOUND_LOG.parent.mkdir(exist_ok=True)
    with NOT_FOUND_LOG.open("a", encoding="utf-8") as log:
        log.write(f"{key}\n")
    cache.add(key)


def was_not_found(artist: str, title: str, sources: tuple[str, ...]) -> bool:
    """Return True when a song has already been logged as missing."""
    return not_found_key(artist, title, sources) in load_not_found_cache()


def source_key(sources: tuple[str, ...]) -> str:
    return ",".join(sources)


def miss_key(artist: str, title: str, sources: tuple[str, ...]) -> str:
    return f"{artist}\t{title}\t{source_key(sources)}"


def load_miss_cache() -> set[str]:
    """Load source-set miss keys once."""
    global _MISS_CACHE
    if _MISS_CACHE is None:
        if MISS_LOG.exists():
            with MISS_LOG.open(encoding="utf-8", newline="") as handle:
                _MISS_CACHE = {
                    (row.get("Key") or "").strip()
                    for row in csv.DictReader(handle)
                    if (row.get("Key") or "").strip()
                }
        else:
            _MISS_CACHE = set()
    return _MISS_CACHE


def was_missed_for_sources(artist: str, title: str, sources: tuple[str, ...]) -> bool:
    """Return True only when the current provider set has already failed."""
    return miss_key(artist, title, sources) in load_miss_cache()


def log_source_miss(artist: str, title: str, sources: tuple[str, ...]) -> None:
    """Record that all enabled providers failed for this song."""
    key = miss_key(artist, title, sources)
    cache = load_miss_cache()
    if key in cache:
        return

    MISS_LOG.parent.mkdir(exist_ok=True)
    exists = MISS_LOG.exists()
    with MISS_LOG.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["Key", "Artist", "Song Title", "Sources"],
        )
        if not exists:
            writer.writeheader()
        writer.writerow({
            "Key": key,
            "Artist": artist,
            "Song Title": title,
            "Sources": source_key(sources),
        })
    cache.add(key)


def load_env_file(path: Path = Path(".env")) -> None:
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

def close_enough(left: str, right: str) -> bool:
    left_norm = safe_filename(left).replace("_", "").casefold()
    right_norm = safe_filename(right).replace("_", "").casefold()
    if not left_norm or not right_norm:
        return False
    return (
        left_norm == right_norm
        or (len(left_norm) >= 5 and left_norm in right_norm)
        or (len(right_norm) >= 5 and right_norm in left_norm)
    )


def fetch_genius_lyrics(
    genius: lyricsgenius.Genius | None,
    artist: str,
    title: str,
) -> LyricsResult | None:
    if genius is None:
        return None
    for search_title in search_title_variants(title):
        try:
            with ThreadPoolExecutor(max_workers=1) as _pool:
                _future = _pool.submit(genius.search_song, search_title, artist)
                try:
                    song = _future.result(timeout=30)
                except FuturesTimeout:
                    print("    timeout", flush=True)
                    continue
        except Exception as exc:
            print(f"    error: {exc}", flush=True)
            continue
        lyrics = clean_provider_lyrics(song.lyrics if song else None)
        if lyrics and is_valid_lyrics(lyrics):
            return LyricsResult(
                text=lyrics,
                source="genius",
                query=search_title,
                url=getattr(song, "url", "") or "",
            )
    return None


def fetch_lrclib_lyrics(artist: str, title: str) -> LyricsResult | None:
    for search_title in search_title_variants(title):
        try:
            response = HTTP_SESSION.get(
                "https://lrclib.net/api/get",
                params={"artist_name": artist, "track_name": search_title},
                timeout=12,
            )
            if response.ok:
                data = response.json()
                lyrics = clean_provider_lyrics(
                    data.get("plainLyrics") or data.get("syncedLyrics")
                )
                if lyrics and is_valid_lyrics(lyrics):
                    return LyricsResult(
                        text=lyrics,
                        source="lrclib",
                        query=search_title,
                        url=f"https://lrclib.net/api/get?artist_name={quote(artist)}&track_name={quote(search_title)}",
                    )
        except Exception as exc:
            print(f"    lrclib error: {exc}", flush=True)

        try:
            response = HTTP_SESSION.get(
                "https://lrclib.net/api/search",
                params={"artist_name": artist, "track_name": search_title},
                timeout=12,
            )
            if not response.ok:
                continue
            for item in response.json()[:5]:
                track_name = str(item.get("trackName") or "")
                artist_name = str(item.get("artistName") or "")
                if not close_enough(search_title, track_name):
                    continue
                if artist_name and not close_enough(artist, artist_name):
                    continue
                lyrics = clean_provider_lyrics(
                    item.get("plainLyrics") or item.get("syncedLyrics")
                )
                if lyrics and is_valid_lyrics(lyrics):
                    return LyricsResult(
                        text=lyrics,
                        source="lrclib",
                        query=search_title,
                        url=f"https://lrclib.net/api/search?artist_name={quote(artist)}&track_name={quote(search_title)}",
                    )
        except Exception as exc:
            print(f"    lrclib search error: {exc}", flush=True)
    return None


def fetch_lyrics_ovh(artist: str, title: str) -> LyricsResult | None:
    for search_title in search_title_variants(title):
        url = f"https://api.lyrics.ovh/v1/{quote(artist, safe='')}/{quote(search_title, safe='')}"
        try:
            response = HTTP_SESSION.get(url, timeout=12)
            if response.status_code == 404:
                continue
            if not response.ok:
                continue
            lyrics = clean_provider_lyrics(response.json().get("lyrics"))
            if lyrics and is_valid_lyrics(lyrics):
                return LyricsResult(
                    text=lyrics,
                    source="lyrics.ovh",
                    query=search_title,
                    url=url,
                )
        except Exception as exc:
            print(f"    lyrics.ovh error: {exc}", flush=True)
    return None


def fetch_lyrics(
    genius: lyricsgenius.Genius | None,
    artist: str,
    title: str,
    sources: tuple[str, ...],
) -> LyricsResult | None:
    for source in sources:
        if source == "genius":
            result = fetch_genius_lyrics(genius, artist, title)
        elif source == "lrclib":
            result = fetch_lrclib_lyrics(artist, title)
        elif source == "lyricsovh":
            result = fetch_lyrics_ovh(artist, title)
        else:
            print(f"    unknown source skipped: {source}", flush=True)
            continue
        if result:
            return result
    return None


# ── per-artist processing ──────────────────────────────────────────────────────

def process_artist(
    genius: lyricsgenius.Genius | None,
    artist_name: str,
    *,
    sources: tuple[str, ...],
    skip_known_not_found: bool = False,
) -> None:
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
    known_missing = 0

    for idx, row in enumerate(eligible, 1):
        title = row["Song Title"].strip()
        lyric_file = out_dir / f"{safe_filename(title)}.txt"

        if lyric_file.exists() and is_valid_lyrics_file(lyric_file):
            skipped += 1
            continue
        if lyric_file.exists():
            lyric_file.unlink()
        if skip_known_not_found and was_missed_for_sources(artist_name, title, sources):
            known_missing += 1
            continue

        print(f"  [{idx}/{total}] {title} ...", end=" ", flush=True)
        result = fetch_lyrics(genius, artist_name, title, sources)

        if result and is_valid_lyrics(result.text):
            lyric_file.write_text(result.text, encoding="utf-8")
            log_source(artist_name, title, result, lyric_file)
            print(f"saved via {result.source}", flush=True)
            saved += 1
        else:
            print("not found", flush=True)
            missing += 1
            log_not_found(artist_name, title, sources)
            log_source_miss(artist_name, title, sources)

    print(
        f"  Result: {saved} saved, {missing} not found, {known_missing} known missing skipped, "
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
        sleep_time=1.5,
        timeout=15,
    )


def parse_sources(value: str) -> tuple[str, ...]:
    aliases = {
        "lyrics.ovh": "lyricsovh",
        "lyrics_ovh": "lyricsovh",
        "ovh": "lyricsovh",
    }
    sources = []
    for item in value.split(","):
        source = aliases.get(item.strip().lower(), item.strip().lower())
        if source:
            sources.append(source)
    valid = {"genius", "lrclib", "lyricsovh"}
    unknown = [source for source in sources if source not in valid]
    if unknown:
        raise argparse.ArgumentTypeError(
            f"Unknown source(s): {', '.join(unknown)}. Use: genius,lrclib,lyricsovh"
        )
    return tuple(sources) or DEFAULT_SOURCES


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
    ap.add_argument("--skip-known-not-found", action="store_true",
                    help="Skip songs already missed by the current source set")
    ap.add_argument("--sources", type=parse_sources, default=DEFAULT_SOURCES,
                    help="Comma-separated lyric sources in order (default: genius,lrclib,lyricsovh)")
    args = ap.parse_args()

    global DISCOG_DIR, LYRICS_DIR, NOT_FOUND_LOG, MISS_LOG, SOURCES_LOG
    DISCOG_DIR    = Path(args.discog_dir)
    LYRICS_DIR    = Path(args.out)
    NOT_FOUND_LOG = LYRICS_DIR / "_NOT_FOUND.log"
    MISS_LOG      = LYRICS_DIR / "_MISSES.csv"
    SOURCES_LOG   = LYRICS_DIR / "_SOURCES.csv"
    load_env_file()

    token = args.token or os.environ.get("GENIUS_TOKEN", "")
    if "genius" in args.sources and not token:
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
    genius = build_genius(token) if "genius" in args.sources else None

    for name in names:
        print(f"\n{'='*55}", flush=True)
        print(f"Artist: {name}", flush=True)
        print(f"{'='*55}", flush=True)
        try:
            process_artist(
                genius,
                name,
                sources=args.sources,
                skip_known_not_found=args.skip_known_not_found,
            )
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
        count = len({
            line.strip()
            for line in NOT_FOUND_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
            if line.strip()
        })
        print(f"Songs not found on Genius: {count}  (see {NOT_FOUND_LOG})", flush=True)


if __name__ == "__main__":
    main()
