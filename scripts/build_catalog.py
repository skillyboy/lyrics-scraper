#!/usr/bin/env python3
"""Build country-aware catalog indexes and mind maps from scraper output.

This script does not move files. It reads:
  - metadata/artist_countries.csv
  - discographies/*.csv
  - lyrics/<Artist>/<Song>.txt

and writes generated catalog files under catalog/.
"""

from __future__ import annotations

import argparse
import csv
import re
import shutil
import sys
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_METADATA = ROOT / "metadata" / "artist_countries.csv"
DEFAULT_EXCLUSIONS = ROOT / "metadata" / "excluded_artists.csv"
DEFAULT_DISCOG_DIR = ROOT / "discographies"
DEFAULT_LYRICS_DIR = ROOT / "lyrics"
DEFAULT_CATALOG_DIR = ROOT / "catalog"

INVALID_LYRIC_MARKERS = (
    "lyrics for this song have yet to be released",
    "lyrics not available",
    "coming soon",
    "embedshare urlcopyembedcopy",
)
MAX_FULL_VALIDATION_READ_BYTES = 64 * 1024
VALIDATION_SAMPLE_BYTES = 8 * 1024

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


@dataclass
class ArtistMeta:
    country: str = "Unclassified"
    region: str = "Unclassified"
    country_code: str = ""
    scene: str = "unknown"
    confidence: str = "low"
    notes: str = "Needs manual country review"


@dataclass
class ArtistStats:
    artist: str
    country: str
    region: str
    country_code: str
    scene: str
    confidence: str
    notes: str
    discography_csv: str
    lyrics_folder: str
    songs: int = 0
    lyrics_saved: int = 0
    missing: int = 0
    song_rows: list[dict[str, str]] = field(default_factory=list)


@dataclass
class ExcludedArtist:
    artist: str
    reason: str
    decision: str


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.lower())
    return re.sub(r"[^a-z0-9]", "", value)


def safe_filename(name: str) -> str:
    name = unicodedata.normalize("NFKD", name)
    name = re.sub(r"[^\w\- ]", "", name).strip()
    name = re.sub(r"\s+", "_", name)
    return name or "unknown"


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


def load_artist_metadata(path: Path) -> dict[str, ArtistMeta]:
    metadata: dict[str, ArtistMeta] = {}
    if not path.exists():
        return metadata

    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            artist = (row.get("Artist") or "").strip()
            if not artist:
                continue
            metadata[normalize(artist)] = ArtistMeta(
                country=(row.get("Country") or "Unclassified").strip() or "Unclassified",
                region=(row.get("Region") or "Unclassified").strip() or "Unclassified",
                country_code=(row.get("CountryCode") or "").strip(),
                scene=(row.get("Scene") or "unknown").strip() or "unknown",
                confidence=(row.get("Confidence") or "low").strip() or "low",
                notes=(row.get("Notes") or "").strip(),
            )
    return metadata


def load_excluded_artists(path: Path) -> dict[str, ExcludedArtist]:
    excluded: dict[str, ExcludedArtist] = {}
    if not path.exists():
        return excluded

    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            artist = (row.get("Artist") or "").strip()
            if not artist:
                continue
            excluded[normalize(artist)] = ExcludedArtist(
                artist=artist,
                reason=(row.get("Reason") or "").strip(),
                decision=(row.get("Decision") or "exclude").strip() or "exclude",
            )
    return excluded


def load_source_map(lyrics_dir: Path) -> dict[str, str]:
    source_log = lyrics_dir / "_SOURCES.csv"
    if not source_log.exists():
        return {}
    with source_log.open(encoding="utf-8", newline="") as handle:
        return {
            (row.get("Key") or "").strip(): (row.get("Source") or "").strip()
            for row in csv.DictReader(handle)
            if (row.get("Key") or "").strip()
        }


def artist_name_from_rows(csv_path: Path, rows: list[dict[str, str]]) -> str:
    for row in rows:
        artist = (row.get("Artist") or "").strip()
        if artist:
            return artist
    return csv_path.stem.replace("_", " ")


def load_discography_rows(csv_path: Path) -> list[dict[str, str]]:
    try:
        with csv_path.open(encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))
    except Exception as exc:
        print(f"Skipping unreadable CSV {csv_path}: {exc}", file=sys.stderr, flush=True)
        return []


def build_catalog(
    metadata_path: Path,
    exclusions_path: Path,
    discog_dir: Path,
    lyrics_dir: Path,
) -> tuple[list[ArtistStats], list[dict[str, str]], list[str], list[dict[str, str]]]:
    metadata = load_artist_metadata(metadata_path)
    excluded = load_excluded_artists(exclusions_path)
    source_map = load_source_map(lyrics_dir)
    artists: list[ArtistStats] = []
    all_songs: list[dict[str, str]] = []
    unclassified: list[str] = []
    excluded_rows: list[dict[str, str]] = []

    for csv_path in sorted(discog_dir.glob("*.csv")):
        if csv_path.name.startswith("_"):
            continue

        rows = load_discography_rows(csv_path)
        if not rows:
            continue

        artist = artist_name_from_rows(csv_path, rows)
        excluded_artist = excluded.get(normalize(artist))
        if excluded_artist:
            excluded_rows.append({
                "Artist": artist,
                "Reason": excluded_artist.reason,
                "Decision": excluded_artist.decision,
                "Discography CSV": str(csv_path.relative_to(ROOT)),
                "Songs": str(len(rows)),
            })
            continue

        meta = metadata.get(normalize(artist), ArtistMeta())
        if normalize(artist) not in metadata or meta.country == "Unclassified":
            unclassified.append(artist)

        lyrics_folder = lyrics_dir / safe_filename(artist)
        stats = ArtistStats(
            artist=artist,
            country=meta.country,
            region=meta.region,
            country_code=meta.country_code,
            scene=meta.scene,
            confidence=meta.confidence,
            notes=meta.notes,
            discography_csv=str(csv_path.relative_to(ROOT)),
            lyrics_folder=str(lyrics_folder.relative_to(ROOT)),
        )

        for row in rows:
            title = (row.get("Song Title") or "").strip()
            if not title:
                continue

            lyric_path = lyrics_folder / f"{safe_filename(title)}.txt"
            saved = is_valid_lyrics(lyric_path)
            status = "saved" if saved else "missing"
            source = source_map.get(f"{artist}\t{title}", "unknown_existing" if saved else "")

            song_row = {
                "Region": stats.region,
                "Country": stats.country,
                "CountryCode": stats.country_code,
                "Scene": stats.scene,
                "Confidence": stats.confidence,
                "Artist": artist,
                "Album": row.get("Album", ""),
                "Type": row.get("Type", ""),
                "Year": row.get("Year", ""),
                "Track #": row.get("Track #", ""),
                "Song Title": title,
                "Lyrics Status": status,
                "Lyrics Source": source,
                "Lyric Path": str(lyric_path.relative_to(ROOT)),
                "Lyrics Search Link": row.get("Lyrics Search Link", ""),
            }

            stats.songs += 1
            stats.lyrics_saved += 1 if saved else 0
            stats.missing += 0 if saved else 1
            stats.song_rows.append(song_row)
            all_songs.append(song_row)

        artists.append(stats)

    artists.sort(key=lambda item: (item.region, item.country, item.artist.lower()))
    all_songs.sort(key=lambda item: (
        item["Region"],
        item["Country"],
        item["Artist"].lower(),
        item["Year"],
        item["Album"].lower(),
        item["Track #"],
        item["Song Title"].lower(),
    ))
    return artists, all_songs, sorted(set(unclassified), key=str.lower), excluded_rows


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def clean_generated_country_views(catalog_dir: Path) -> None:
    countries_dir = catalog_dir / "countries"
    if countries_dir.exists():
        shutil.rmtree(countries_dir)


def country_rows(artists: list[ArtistStats]) -> list[dict[str, object]]:
    grouped: dict[tuple[str, str, str], list[ArtistStats]] = defaultdict(list)
    for artist in artists:
        grouped[(artist.region, artist.country, artist.country_code)].append(artist)

    rows = []
    for (region, country, country_code), items in sorted(grouped.items()):
        rows.append({
            "Region": region,
            "Country": country,
            "CountryCode": country_code,
            "Artists": len(items),
            "Songs": sum(item.songs for item in items),
            "Lyrics Saved": sum(item.lyrics_saved for item in items),
            "Lyrics Missing": sum(item.missing for item in items),
        })
    return rows


def artist_rows(artists: list[ArtistStats]) -> list[dict[str, object]]:
    return [
        {
            "Region": item.region,
            "Country": item.country,
            "CountryCode": item.country_code,
            "Scene": item.scene,
            "Artist": item.artist,
            "Songs": item.songs,
            "Lyrics Saved": item.lyrics_saved,
            "Lyrics Missing": item.missing,
            "Confidence": item.confidence,
            "Discography CSV": item.discography_csv,
            "Lyrics Folder": item.lyrics_folder,
            "Notes": item.notes,
        }
        for item in artists
    ]


def mindmap_label(value: str) -> str:
    value = re.sub(r"[\r\n\t]+", " ", value)
    return value.replace("(", "-").replace(")", "-").replace("[", "-").replace("]", "-").strip()


def build_mermaid_mindmap(
    artists: list[ArtistStats],
    include_song_titles: bool,
    max_artists_per_country: int,
    max_songs_per_artist: int,
) -> str:
    by_region: dict[str, dict[str, list[ArtistStats]]] = defaultdict(lambda: defaultdict(list))
    for artist in artists:
        by_region[artist.region][artist.country].append(artist)

    lines = ["mindmap", "  root((Lyrics Scraper Catalog))"]
    for region in sorted(by_region):
        region_artists = [artist for items in by_region[region].values() for artist in items]
        region_songs = sum(artist.songs for artist in region_artists)
        lines.append(f"    {mindmap_label(region)} - {len(region_artists)} artists - {region_songs} songs")
        for country in sorted(by_region[region]):
            items = sorted(by_region[region][country], key=lambda item: (-item.songs, item.artist.lower()))
            country_songs = sum(item.songs for item in items)
            country_saved = sum(item.lyrics_saved for item in items)
            lines.append(
                f"      {mindmap_label(country)} - {len(items)} artists - "
                f"{country_songs} songs - {country_saved} lyrics saved"
            )
            for artist in items[:max_artists_per_country]:
                lines.append(
                    f"        {mindmap_label(artist.artist)} - {artist.songs} songs - "
                    f"{artist.lyrics_saved} saved - {artist.missing} missing"
                )
                if include_song_titles:
                    for song in artist.song_rows[:max_songs_per_artist]:
                        lines.append(
                            f"          {mindmap_label(song['Song Title'])} - "
                            f"{song['Lyrics Status']}"
                        )
                    if len(artist.song_rows) > max_songs_per_artist:
                        lines.append(f"          plus {len(artist.song_rows) - max_songs_per_artist} more songs")
            if len(items) > max_artists_per_country:
                lines.append(f"        plus {len(items) - max_artists_per_country} more artists")
    return "\n".join(lines) + "\n"


def build_markdown_mindmap(artists: list[ArtistStats]) -> str:
    by_region: dict[str, dict[str, list[ArtistStats]]] = defaultdict(lambda: defaultdict(list))
    for artist in artists:
        by_region[artist.region][artist.country].append(artist)

    total_songs = sum(artist.songs for artist in artists)
    total_saved = sum(artist.lyrics_saved for artist in artists)
    lines = [
        "# Lyrics Catalog Mind Map",
        "",
        f"- Lyrics Scraper Catalog ({len(artists)} artists, {total_songs} songs, {total_saved} lyrics saved)",
    ]
    for region in sorted(by_region):
        region_artists = [artist for items in by_region[region].values() for artist in items]
        region_songs = sum(artist.songs for artist in region_artists)
        lines.append(f"  - {region} ({len(region_artists)} artists, {region_songs} songs)")
        for country in sorted(by_region[region]):
            items = sorted(by_region[region][country], key=lambda item: (-item.songs, item.artist.lower()))
            country_songs = sum(item.songs for item in items)
            country_saved = sum(item.lyrics_saved for item in items)
            country_missing = sum(item.missing for item in items)
            lines.append(
                f"    - {country} ({len(items)} artists, {country_songs} songs, "
                f"{country_saved} saved, {country_missing} missing)"
            )
            for artist in items:
                lines.append(
                    f"      - {artist.artist}: {artist.songs} songs, "
                    f"{artist.lyrics_saved} saved, {artist.missing} missing"
                )
    return "\n".join(lines) + "\n"


def write_country_views(catalog_dir: Path, artists: list[ArtistStats]) -> None:
    countries_dir = catalog_dir / "countries"
    countries_dir.mkdir(parents=True, exist_ok=True)

    by_country: dict[tuple[str, str], list[ArtistStats]] = defaultdict(list)
    for artist in artists:
        by_country[(artist.region, artist.country)].append(artist)

    for (region, country), items in by_country.items():
        country_dir = countries_dir / safe_filename(country)
        country_dir.mkdir(parents=True, exist_ok=True)
        sorted_items = sorted(items, key=lambda item: item.artist.lower())
        country_songs = [song for item in sorted_items for song in item.song_rows]

        write_csv(
            country_dir / "artists.csv",
            [
                "Region", "Country", "CountryCode", "Scene", "Artist", "Songs",
                "Lyrics Saved", "Lyrics Missing", "Confidence", "Discography CSV",
                "Lyrics Folder", "Notes",
            ],
            artist_rows(sorted_items),
        )
        write_csv(
            country_dir / "songs.csv",
            [
                "Region", "Country", "CountryCode", "Scene", "Artist", "Album",
                "Confidence", "Type", "Year", "Track #", "Song Title", "Lyrics Status",
                "Lyrics Source", "Lyric Path", "Lyrics Search Link",
            ],
            country_songs,
        )
        (country_dir / "README.md").write_text(
            f"# {country}\n\n"
            f"Region: {region}\n\n"
            f"Artists: {len(sorted_items)}\n\n"
            f"Songs: {len(country_songs)}\n\n"
            "Files:\n"
            "- `artists.csv` - artist-level catalog for this country.\n"
            "- `songs.csv` - song-level catalog for this country.\n",
            encoding="utf-8",
        )


def write_catalog_readme(catalog_dir: Path, artists: list[ArtistStats], unclassified: list[str]) -> None:
    total_songs = sum(artist.songs for artist in artists)
    total_saved = sum(artist.lyrics_saved for artist in artists)
    total_missing = sum(artist.missing for artist in artists)
    text = (
        "# Generated Catalog\n\n"
        "This folder is generated by `python scripts/build_catalog.py`.\n\n"
        "It organizes scraper output without moving the source files in `discographies/` "
        "or `lyrics/`.\n\n"
        f"- Artists: {len(artists)}\n"
        f"- Songs: {total_songs}\n"
        f"- Lyrics saved: {total_saved}\n"
        f"- Lyrics missing: {total_missing}\n"
        f"- Unclassified artists: {len(unclassified)}\n\n"
        "Important files:\n"
        "- `mindmap.md` - readable country/artist mind map.\n"
        "- `mindmap.mmd` - Mermaid mind map source.\n"
        "- `country_index.csv` - country-level totals.\n"
        "- `artist_index.csv` - artist-level totals and metadata.\n"
        "- `song_index.csv` - song-level rows for filtering and later classification.\n"
        "- `excluded_artists.csv` - reviewed artists intentionally excluded from curated views.\n"
        "- `unclassified_artists.csv` - artists that need country review.\n"
        "- `countries/` - per-country artist and song indexes.\n"
    )
    catalog_dir.mkdir(parents=True, exist_ok=True)
    (catalog_dir / "README.md").write_text(text, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build country-aware catalog CSVs and mind maps."
    )
    parser.add_argument("--metadata", default=str(DEFAULT_METADATA), help="Artist country metadata CSV.")
    parser.add_argument("--exclusions", default=str(DEFAULT_EXCLUSIONS), help="CSV of artists excluded from catalog/training views.")
    parser.add_argument("--discog-dir", default=str(DEFAULT_DISCOG_DIR), help="Discography CSV folder.")
    parser.add_argument("--lyrics-dir", default=str(DEFAULT_LYRICS_DIR), help="Lyrics folder.")
    parser.add_argument("--out", default=str(DEFAULT_CATALOG_DIR), help="Generated catalog output folder.")
    parser.add_argument("--include-song-titles", action="store_true", help="Include song title nodes in the Mermaid mind map.")
    parser.add_argument("--max-artists-per-country", type=int, default=120, help="Limit artist nodes per country in Mermaid output.")
    parser.add_argument("--max-songs-per-artist", type=int, default=25, help="Limit song nodes per artist when --include-song-titles is used.")
    args = parser.parse_args()

    metadata_path = Path(args.metadata)
    exclusions_path = Path(args.exclusions)
    discog_dir = Path(args.discog_dir)
    lyrics_dir = Path(args.lyrics_dir)
    catalog_dir = Path(args.out)

    artists, songs, unclassified, excluded_rows = build_catalog(metadata_path, exclusions_path, discog_dir, lyrics_dir)
    clean_generated_country_views(catalog_dir)

    write_csv(
        catalog_dir / "country_index.csv",
        ["Region", "Country", "CountryCode", "Artists", "Songs", "Lyrics Saved", "Lyrics Missing"],
        country_rows(artists),
    )
    write_csv(
        catalog_dir / "artist_index.csv",
        [
            "Region", "Country", "CountryCode", "Scene", "Artist", "Songs",
            "Lyrics Saved", "Lyrics Missing", "Confidence", "Discography CSV",
            "Lyrics Folder", "Notes",
        ],
        artist_rows(artists),
    )
    write_csv(
        catalog_dir / "song_index.csv",
        [
            "Region", "Country", "CountryCode", "Scene", "Artist", "Album",
            "Confidence", "Type", "Year", "Track #", "Song Title", "Lyrics Status",
            "Lyrics Source", "Lyric Path", "Lyrics Search Link",
        ],
        songs,
    )
    write_csv(
        catalog_dir / "unclassified_artists.csv",
        ["Artist"],
        [{"Artist": artist} for artist in unclassified],
    )
    write_csv(
        catalog_dir / "excluded_artists.csv",
        ["Artist", "Reason", "Decision", "Discography CSV", "Songs"],
        excluded_rows,
    )

    catalog_dir.mkdir(parents=True, exist_ok=True)
    (catalog_dir / "mindmap.md").write_text(build_markdown_mindmap(artists), encoding="utf-8")
    (catalog_dir / "mindmap.mmd").write_text(
        build_mermaid_mindmap(
            artists,
            include_song_titles=args.include_song_titles,
            max_artists_per_country=args.max_artists_per_country,
            max_songs_per_artist=args.max_songs_per_artist,
        ),
        encoding="utf-8",
    )
    write_country_views(catalog_dir, artists)
    write_catalog_readme(catalog_dir, artists, unclassified)

    print(f"Catalog written to {catalog_dir.relative_to(ROOT)}")
    print(f"Artists: {len(artists)}")
    print(f"Songs: {len(songs)}")
    print(f"Unclassified artists: {len(unclassified)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
