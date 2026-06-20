#!/usr/bin/env python3
"""Build per-artist discography CSVs (album, year, track #, title, lyrics-search link).

Data source: Deezer public API — free, no API key, no auth.
Output: one CSV per artist in ./discographies/, named after the artist,
plus a combined _ALL_ARTISTS.csv.

RUN IT (unattended):
    pip install requests
    python afro_discographies.py                 # built-in ~35-artist starter list
    python afro_discographies.py --file artists.txt
    python afro_discographies.py "Asake" "Tems"
    python afro_discographies.py --include-singles
    python afro_discographies.py --refresh --include-singles

Rate-limit handling:
- Adaptive throttle: a token-bucket keeps us under ~45 req / 5s.
- On any quota error Deezer sends, we exponential-backoff (1,2,4,8,16s) and retry.
- Auto-resume: artists already written in ./discographies/ are skipped, so a
  crash or Ctrl-C costs you nothing — just run the same command again.

It is safe to leave running. A ~35 artist run is a few minutes.
"""

import argparse, csv, re, sys, time, unicodedata, collections
from pathlib import Path
from urllib.parse import quote_plus
import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

API = "https://api.deezer.com"
ROOT = Path(__file__).resolve().parent
DEFAULT_EXCLUSIONS = ROOT / "metadata" / "excluded_artists.csv"
FIELDS = ["Artist","Album","Type","Year","Track #","Song Title","Lyrics Search Link"]
GENERIC_TITLES = {"intro","outro","interlude","skit"}

STARTER_ARTISTS = [
    "Burna Boy","Wizkid","Davido","Asake","Rema",
    "Tems","Ayra Starr","Fireboy DML","Omah Lay","Olamide",
    "Tiwa Savage","Adekunle Gold","Kizz Daniel","Seyi Vibez","Shallipopi",
    "Fela Kuti","2Baba","P-Square","Flavour","Phyno","Mr Eazi","Yemi Alade",
    "Sarkodie","Black Sherif","Stonebwoy","Shatta Wale",
    "Diamond Platnumz","Harmonize",
    "Tyla","Master KG","Kabza De Small","Nasty C",
    "Fally Ipupa","Angelique Kidjo","Youssou N'Dour",
]

# ---- adaptive rate limiter: token bucket, ~45 requests per 5 seconds ----
class Throttle:
    def __init__(self, max_calls=45, per=5.0):
        self.max, self.per, self.calls = max_calls, per, collections.deque()
    def wait(self):
        now = time.monotonic()
        while self.calls and now - self.calls[0] > self.per:
            self.calls.popleft()
        if len(self.calls) >= self.max:
            time.sleep(self.per - (now - self.calls[0]) + 0.05)
        self.calls.append(time.monotonic())

throttle = Throttle()
session = requests.Session()
session.headers["User-Agent"] = "discography-csv-builder/2.0"

def get(url, params=None):
    for attempt in range(6):
        throttle.wait()
        try:
            r = session.get(url, params=params, timeout=25)
            if r.ok:
                data = r.json()
                if isinstance(data, dict) and data.get("error"):
                    wait = min(2**attempt, 16)
                    print(f"    quota/error, backing off {wait}s", flush=True)
                    time.sleep(wait); continue
                return data
            if r.status_code in (429, 403):
                time.sleep(min(2**attempt, 16)); continue
        except requests.RequestException:
            time.sleep(min(2**attempt, 16))
    raise RuntimeError(f"request failed after retries: {url}")

def find_artist(name):
    hits = get(f"{API}/search/artist", {"q": name}).get("data", [])
    return hits[0] if hits else None

def artist_albums(aid, include_singles):
    out, url = [], f"{API}/artist/{aid}/albums?limit=100"
    while url:
        d = get(url); out += d.get("data", []); url = d.get("next")
    keep = {"album","ep"} | ({"single"} if include_singles else set())
    return [a for a in out if a.get("record_type") in keep]

def album_tracks(alid):
    out, url = [], f"{API}/album/{alid}/tracks?limit=100"
    while url:
        d = get(url); out += d.get("data", []); url = d.get("next")
    return out

def norm(t):
    t = unicodedata.normalize("NFKD", t.lower())
    t = re.sub(r"\(.*?\)|\[.*?\]", "", t)
    return re.sub(r"[^a-z0-9]", "", t)

def normalize_artist(n):
    n = unicodedata.normalize("NFKD", n.lower())
    return re.sub(r"[^a-z0-9]", "", n)

def load_exclusions(path):
    if not path.exists():
        return set()
    excluded = set()
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            artist = (row.get("Artist") or "").strip()
            if artist:
                excluded.add(normalize_artist(artist))
    return excluded

def safe_filename(n):
    return re.sub(r"[^\w\- ]","",n).strip().replace(" ","_") or "artist"

def lyrics_link(a,t):
    return f"https://genius.com/search?q={quote_plus(a+' '+t)}"

def fetch_one(name, outdir, include_singles, refresh=False):
    art = find_artist(name)
    if not art:
        print(f"  !! not found: {name}", flush=True); return None
    fn = outdir / f"{safe_filename(art['name'])}.csv"
    if fn.exists() and not refresh:
        print(f"  skip (already done): {art['name']}", flush=True); return fn
    print(f"  matched: {art['name']}", flush=True)
    rows, seen = [], set()
    albums = sorted(artist_albums(art["id"], include_singles),
                    key=lambda a: a.get("release_date") or "9999")
    for alb in albums:
        yr = (alb.get("release_date") or "")[:4]
        for i, t in enumerate(album_tracks(alb["id"]), 1):
            k = norm(t["title"])
            if k in seen and k not in GENERIC_TITLES: continue
            seen.add(k)
            rows.append({"Artist":art["name"],"Album":alb["title"],
                         "Type":alb.get("record_type",""),"Year":yr,
                         "Track #":i,"Song Title":t["title"],
                         "Lyrics Search Link":lyrics_link(art["name"],t["title"])})
    if not rows:
        print(f"  !! no tracks: {art['name']}", flush=True); return None
    with fn.open("w",newline="",encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS); w.writeheader(); w.writerows(rows)
    print(f"  OK {art['name']}: {len(rows)} songs -> {fn.name}", flush=True)
    return fn

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("artists", nargs="*")
    ap.add_argument("--file")
    ap.add_argument("--include-singles", action="store_true")
    ap.add_argument("--refresh", action="store_true",
                    help="Rebuild existing artist CSVs instead of skipping them")
    ap.add_argument("--exclusions", default=str(DEFAULT_EXCLUSIONS),
                    help="CSV of artists to exclude from builds and _ALL_ARTISTS.csv")
    ap.add_argument("--out", default="discographies")
    a = ap.parse_args()
    if a.file:
        names = [l.strip() for l in Path(a.file).read_text(encoding="utf-8").splitlines() if l.strip()]
    elif a.artists:
        names = a.artists
    else:
        names = STARTER_ARTISTS
    exclusions = load_exclusions(Path(a.exclusions))
    names = [name for name in names if normalize_artist(name) not in exclusions]
    outdir = Path(a.out); outdir.mkdir(exist_ok=True)
    written = []
    for n in names:
        print(f"Fetching {n} ...", flush=True)
        try:
            fn = fetch_one(n, outdir, a.include_singles, a.refresh)
            if fn: written.append(fn)
        except Exception as e:
            print(f"  !! error on {n}: {e}", file=sys.stderr, flush=True)
    # combined master CSV
    combined = outdir / "_ALL_ARTISTS.csv"
    seen_header = False
    with combined.open("w",newline="",encoding="utf-8") as out:
        w = csv.writer(out)
        for fn in sorted(outdir.glob("*.csv")):
            if fn.name == combined.name: continue
            with fn.open(encoding="utf-8") as f:
                rows = list(csv.reader(f))
                if not rows: continue
                first_artist = rows[1][0] if len(rows) > 1 and rows[1] else fn.stem.replace("_", " ")
                if normalize_artist(first_artist) in exclusions:
                    continue
                if not seen_header:
                    w.writerow(rows[0]); seen_header = True
                w.writerows(rows[1:])
    print(f"\nDone. CSVs in ./{outdir}/  (+ {combined.name})", flush=True)

if __name__ == "__main__":
    main()
