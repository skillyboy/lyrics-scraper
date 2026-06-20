#!/usr/bin/env python3
"""Discover likely African music artists from Deezer search and append them."""

from __future__ import annotations

import argparse
import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

API = "https://api.deezer.com"
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EXCLUSIONS = ROOT / "metadata" / "excluded_artists.csv"
DEFAULT_TOP_ARTISTS = [
    "CKay", "Joeboy", "Mayorkun", "Tekno", "Wande Coal", "BNXN", "Victony",
    "Ruger", "Oxlade", "Lojay", "Young Jonn", "Zinoleesky", "Naira Marley",
    "Blaqbonez", "ODUMODUBLVCK", "Spyro", "Qing Madi", "Libianca",
    "King Promise", "KiDi", "Kuami Eugene", "Gyakie", "Amaarae", "Camidoh",
    "DarkoVibes", "Lasmid", "DJ Maphorisa", "Focalistic", "Uncle Waffles",
    "Musa Keys", "Kelvin Momo", "Busta 929", "Mellow & Sleazy", "Makhadzi",
    "Sjava", "Cassper Nyovest", "AKA", "Sho Madjozi", "Ami Faku",
    "Nomfundo Moh", "Sun-El Musician", "Rayvanny", "Zuchu", "Mbosso",
    "Ali Kiba", "Sauti Sol", "Bien", "Khaligraph Jones", "Nyashinski",
    "Innoss'B", "Tiken Jah Fakoly", "Salif Keita", "Oumou Sangare",
    "Fatoumata Diawara", "MHD", "Aya Nakamura",
    # Extended seed — Naija new wave
    "Portable", "Mohbad", "Bayanni", "Crayon", "Fave", "Aymos", "Musa Keys",
    "T-Classic", "Bella Shmurda", "Ladipoe", "Bnxn", "Tycoon", "Kizz Daniel",
    "Pheelz", "Magixx", "Yemi Alade", "Umu Obiligbo",
    "Falz", "Simi", "Yung6ix", "Jesse Jagz", "Ycee", "Reminisce",
    # East Africa
    "Marioo", "Harmonize", "Kusah", "Nandy", "Jay Melody", "Barnaba",
    "Nviiri the Storyteller", "Bensoul", "Nikita Kering",
    # Southern Africa
    "Mlindo The Vocalist", "Samthing Soweto", "Msaki", "Langa Mavuso",
    "Lady Du", "Boohle", "Nkosazana Daughter", "Young Stunna",
    "Kabza De Small", "Sha Sha", "Mpho Sebina",
    # West Africa (Ghana/Francophone)
    "Stonebwoy", "Kojo Antwi", "Efya", "Okyeame Kwame", "R2Bees",
    "Kofi Kinaata", "Becca", "Akwaboah", "Fameye", "Strongman",
    "Medikal", "Kelvyn Boy", "Kwesi Arthur", "Darkovibes",
    "Fally Ipupa", "Gims", "Dadju", "Maitre Gims", "Locko",
    # North/Horn Africa
    "Khaled", "Maître Gims", "Soolking", "Lotfi DK",
]

DEFAULT_GENRE_QUERIES = [
    "afrobeats", "afropop", "afro pop Nigeria", "afro soul South Africa",
    "amapiano", "afro house", "naija music", "highlife Ghana",
    "bongo flava Tanzania", "zilizopendwa Kenya", "afro trap",
    "francophone afro", "afro R&B", "afroswing", "gengetone Kenya",
    "afro dancehall", "afrobeat Fela", "juju music Nigeria",
]

DEFAULT_EXCLUDED_ARTISTS = {
    # False positives found by local runs and country catalog review.
    "amapiano",
    "bensonboone",
    "countrybeat",
    "orquestraouropreto",
    "zgroop",
    "afrocubanallstars",
}


@dataclass(frozen=True)
class Candidate:
    name: str
    fans: int
    deezer_id: int
    query: str


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.lower())
    return re.sub(r"[^a-z0-9]", "", value)


def load_existing(path: Path) -> tuple[list[str], set[str]]:
    if not path.exists():
        return [], set()
    names = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    return names, {normalize(name) for name in names}


def load_exclusions(path: Path) -> set[str]:
    exclusions = set(DEFAULT_EXCLUDED_ARTISTS)
    if not path.exists():
        return exclusions
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines()[1:]:
        parts = [part.strip() for part in line.split(",")]
        if parts and parts[0]:
            exclusions.add(normalize(parts[0]))
    return exclusions


def deezer_get(session: requests.Session, url: str, params: dict | None = None) -> dict:
    for attempt in range(5):
        response = session.get(url, params=params, timeout=25)
        if response.ok:
            data = response.json()
            if isinstance(data, dict) and data.get("error"):
                time.sleep(min(2**attempt, 16))
                continue
            return data
        if response.status_code in {403, 429, 500, 502, 503, 504}:
            time.sleep(min(2**attempt, 16))
            continue
        response.raise_for_status()
    raise RuntimeError(f"Deezer request failed after retries: {url}")


def search_exact_artist(session: requests.Session, name: str, min_fans: int) -> Candidate | None:
    data = deezer_get(
        session,
        f"{API}/search/artist",
        {"q": name, "limit": 10},
    )
    hits = data.get("data", [])
    if not hits:
        return None

    normalized_name = normalize(name)
    exact_hits = [item for item in hits if normalize(item.get("name") or "") == normalized_name]
    item = exact_hits[0] if exact_hits else hits[0]
    fans = int(item.get("nb_fan") or 0)
    if fans < min_fans:
        return None
    return Candidate(
        name=(item.get("name") or name).strip(),
        fans=fans,
        deezer_id=int(item.get("id") or 0),
        query="top-list",
    )


def search_query_candidates(
    session: requests.Session,
    queries: list[str],
    min_fans: int,
) -> list[Candidate]:
    found: dict[str, Candidate] = {}

    for query in queries:
        data = deezer_get(
            session,
            f"{API}/search/artist",
            {"q": query, "limit": 50},
        )
        for item in data.get("data", []):
            name = (item.get("name") or "").strip()
            if not name:
                continue
            fans = int(item.get("nb_fan") or 0)
            deezer_id = int(item.get("id") or 0)
            if fans < min_fans:
                continue
            key = normalize(name)
            candidate = Candidate(name=name, fans=fans, deezer_id=deezer_id, query=query)
            old = found.get(key)
            if old is None or candidate.fans > old.fans:
                found[key] = candidate
        time.sleep(0.2)

    return list(found.values())


def search_candidates(top_artists: list[str], queries: list[str], min_fans: int) -> list[Candidate]:
    session = requests.Session()
    session.headers["User-Agent"] = "lyrics-scraper-artist-discovery/1.0"
    found: dict[str, Candidate] = {}

    for name in top_artists:
        candidate = search_exact_artist(session, name, min_fans)
        if candidate:
            found[normalize(candidate.name)] = candidate
        time.sleep(0.2)

    for candidate in search_query_candidates(session, queries, min_fans):
        old = found.get(normalize(candidate.name))
        if old is None or candidate.fans > old.fans:
            found[normalize(candidate.name)] = candidate

    return sorted(found.values(), key=lambda c: (-c.fans, c.name.lower()))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Append likely top African artists discovered from Deezer search."
    )
    parser.add_argument("--file", default="artists.txt", help="Artist list to update.")
    parser.add_argument("--max-new", type=int, default=10, help="Maximum artists to append.")
    parser.add_argument("--min-fans", type=int, default=5000, help="Minimum Deezer fan count.")
    parser.add_argument("--top-artist", action="append", dest="top_artists", help="Known top artist to verify and add. Can be repeated.")
    parser.add_argument("--query", action="append", dest="queries", default=[], help="Loose discovery query. Can be repeated; use sparingly because broad search can be noisy.")
    parser.add_argument("--exclude-file", default=str(DEFAULT_EXCLUSIONS), help="CSV of artists to block from discovery.")
    parser.add_argument("--dry-run", action="store_true", help="Print discoveries without editing the file.")
    args = parser.parse_args()

    artist_file = Path(args.file)
    existing_names, existing_keys = load_existing(artist_file)
    excluded_keys = load_exclusions(Path(args.exclude_file))
    top_artists = args.top_artists or DEFAULT_TOP_ARTISTS
    queries = args.queries or DEFAULT_GENRE_QUERIES
    candidates = [
        c for c in search_candidates(top_artists, queries, args.min_fans)
        if normalize(c.name) not in existing_keys
        and normalize(c.name) not in excluded_keys
    ]
    additions = candidates[: args.max_new]

    print(f"Existing artists: {len(existing_names)}")
    print(f"Candidate artists after filtering: {len(candidates)}")
    if additions:
        print("New artists:")
        for candidate in additions:
            print(
                f"  {candidate.name} "
                f"(fans={candidate.fans}, deezer_id={candidate.deezer_id}, query={candidate.query})"
            )
    else:
        print("No new artists found.")

    if additions and not args.dry_run:
        prefix = "\n" if artist_file.exists() and artist_file.read_text(encoding="utf-8").strip() else ""
        with artist_file.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(prefix)
            for candidate in additions:
                handle.write(f"{candidate.name}\n")

    return 0


if __name__ == "__main__":
    sys.exit(main())
