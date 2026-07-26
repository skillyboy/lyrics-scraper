#!/usr/bin/env python3
"""Create an original song from abstract signals in the local lyrics corpus.

The generator never places source lyric lines in the model prompt. It profiles
theme vocabulary, line rhythm, rhyme endings, and regional coverage, then uses
those aggregate signals to guide either a local Ollama model or an offline
structured composer. Generated text is checked for exact source-line and long
n-gram overlap before it is written.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import statistics
import sys
import unicodedata
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CATALOG = ROOT / "catalog" / "song_index.csv"
DEFAULT_LYRICS_ROOT = ROOT / "lyrics"
DEFAULT_DATASET = ROOT / "data" / "training" / "lyrics_dataset.jsonl"
DEFAULT_OUT_DIR = ROOT / "generated"

THEME_KEYWORDS = {
    "love": ("love", "heart", "baby", "darling", "kiss", "touch", "forever", "devotion", "lover"),
    "hope": ("hope", "dream", "rise", "light", "future", "believe", "freedom", "faith", "tomorrow"),
    "dance": ("dance", "party", "vibe", "night", "floor", "move", "rhythm", "music", "lights"),
}
STOP_WORDS = {
    "about", "after", "again", "against", "ain", "all", "also", "and", "another", "are", "around", "away",
    "back", "because", "been", "before", "being", "but", "came", "can", "come", "could", "did", "didn",
    "does", "don", "don't", "down", "each", "even", "every", "for", "from", "get", "give", "got", "had", "has", "have",
    "her", "here", "him", "his", "how", "into", "its", "just", "keep", "know", "let", "like", "make",
    "more", "most", "much", "must", "need", "never", "not", "now", "off", "only", "other", "our", "out",
    "one", "over", "own", "said", "say", "see", "she", "should", "some", "take", "than", "that", "the", "their",
    "them", "then", "there", "these", "they", "thing", "this", "those", "through", "time", "too", "under",
    "very", "want", "was", "way", "were", "what", "when", "where", "which", "while", "who", "why", "will",
    "with", "would", "yeah", "you", "your", "youre", "you're", "we", "were", "i", "im", "i'm", "ive", "i've", "it's", "me", "my",
    "ooh", "ohh", "ayy", "aye", "whoa", "woah", "la", "na",
}
VERNACULAR_WORDS = {
    "abi", "abeg", "am", "chale", "dey", "eish", "jo", "oya", "sabi", "sha", "shey", "wahala", "yebo",
}
PROFILE_NOISE_WORDS = {"feat", "featuring", "intro", "lil", "outro", "remix", "verse"}
INVALID_MARKERS = (
    "lyrics for this song have yet to be released",
    "lyrics not available",
    "coming soon",
    "embedshare urlcopyembedcopy",
)
WORD_RE = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?", re.UNICODE)
SECTION_RE = re.compile(r"^\s*(?:\[|#)?\s*(title|verse(?:\s+\d+)?|pre-chorus|chorus|bridge|outro)\s*:?(?:\]|#)?\s*$", re.I)
EXCLUDED_REGIONS = {"non-african/review", "unclassified"}
EXCLUDED_SCENES = {"non_african", "unknown", "genre"}

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


@dataclass
class CorpusDocument:
    artist: str
    title: str
    country: str
    path: Path
    text: str
    theme_hits: int
    reference_match: bool = False


@dataclass
class InspirationProfile:
    theme: str
    source_songs: int
    source_countries: list[str]
    median_words_per_line: int
    vocabulary: list[str]
    rhyme_endings: list[str]
    vernacular: list[str]


@dataclass
class SongBlueprint:
    """A section-by-section narrative plan derived from corpus-level signals."""

    focus: str
    scene: str
    tension: str
    turn: str
    resolution: str
    hook_concept: str
    lexical_anchors: list[str]
    section_goals: dict[str, str]


@dataclass
class DraftQualityReport:
    score: float
    lyric_lines: int
    hook_repetitions: int
    theme_term_hits: int
    median_words_per_line: int
    repeated_non_chorus_lines: int


@dataclass
class OriginalityReport:
    exact_source_lines: int
    overlapping_ngrams: int
    ngram_size: int

    @property
    def passed(self) -> bool:
        return self.exact_source_lines == 0 and self.overlapping_ngrams <= 2


@dataclass(frozen=True)
class SongReference:
    artist: str
    title: str


@dataclass
class SourcedLine:
    text: str
    artist: str
    title: str
    country: str
    score: int
    reference_match: bool


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = value.replace(" ", " ")
    value = re.sub(r"[ \t]+", " ", value)
    return re.sub(r"\n{3,}", "\n\n", value).strip()


def words(value: str) -> list[str]:
    return [token.lower().replace("’", "'") for token in WORD_RE.findall(value)]


def theme_terms(theme: str) -> list[str]:
    requested = [item.strip().lower() for item in re.split(r"[,;]", theme) if item.strip()]
    terms: list[str] = []
    for item in requested:
        if item in THEME_KEYWORDS:
            terms.extend(THEME_KEYWORDS[item])
        else:
            terms.extend(words(item) or [item])
    return list(dict.fromkeys(terms or THEME_KEYWORDS["love"]))


def safe_filename(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    value = re.sub(r"[^A-Za-z0-9_-]+", "_", value).strip("_")
    return value or "new_song"


def read_catalog(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def lyric_path_for(row: dict[str, str], lyrics_root: Path) -> Path | None:
    raw_path = (row.get("Lyric Path") or "").strip()
    if not raw_path:
        return None
    path = Path(raw_path)
    if path.is_absolute():
        return path
    root_relative = ROOT / path
    if root_relative.exists():
        return root_relative
    return lyrics_root / path.name


def usable_row(row: dict[str, str]) -> bool:
    return (
        (row.get("Lyrics Status") or "").strip().lower() == "saved"
        and (row.get("Region") or "").strip().lower() not in EXCLUDED_REGIONS
        and (row.get("Scene") or "").strip().lower() not in EXCLUDED_SCENES
        and (row.get("Confidence") or "").strip().lower() != "low"
    )


def country_matches(value: str, country_filter: str) -> bool:
    if not country_filter:
        return True
    return value.strip().casefold() == country_filter.strip().casefold()


def normalize_match_key(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    value = re.sub(r"[^A-Za-z0-9]+", " ", value).strip().casefold()
    return re.sub(r"\s+", " ", value)


def parse_song_references(values: list[str]) -> list[SongReference]:
    references: list[SongReference] = []
    for raw_value in values:
        value = raw_value.strip()
        if not value:
            continue
        for separator in ("::", " - ", "|"):
            if separator in value:
                artist, title = value.split(separator, 1)
                references.append(SongReference(artist=artist.strip(), title=title.strip()))
                break
        else:
            references.append(SongReference(artist="", title=value))
    return references


def matches_reference(artist: str, title: str, references: list[SongReference]) -> bool:
    artist_key = normalize_match_key(artist)
    title_key = normalize_match_key(title)
    for reference in references:
        if title_key != normalize_match_key(reference.title):
            continue
        if not reference.artist or artist_key == normalize_match_key(reference.artist):
            return True
    return False


def load_documents(
    rows: list[dict[str, str]],
    lyrics_root: Path,
    terms: list[str],
    max_sources: int,
    country_filter: str = "",
    references: list[SongReference] | None = None,
) -> list[CorpusDocument]:
    candidates: list[CorpusDocument] = []
    term_set = set(terms)
    references = references or []
    for row in rows:
        if not usable_row(row):
            continue
        if not country_matches(row.get("Country") or "", country_filter):
            continue
        artist = (row.get("Artist") or "").strip()
        title = (row.get("Song Title") or "").strip()
        reference_match = matches_reference(artist, title, references)
        path = lyric_path_for(row, lyrics_root)
        if path is None or not path.is_file():
            continue
        try:
            if not 160 <= path.stat().st_size <= 120_000:
                continue
            text = normalize_text(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        lowered = text.lower()
        if any(marker in lowered for marker in INVALID_MARKERS):
            continue
        token_counts = Counter(words(text))
        hits = sum(token_counts[term] for term in term_set)
        if hits or reference_match:
            candidates.append(CorpusDocument(
                artist=artist,
                title=title,
                country=(row.get("Country") or "").strip(),
                path=path,
                text=text,
                theme_hits=hits,
                reference_match=reference_match,
            ))

    candidates.sort(
        key=lambda item: (
            0 if item.reference_match else 1,
            -item.theme_hits,
            item.artist.casefold(),
            item.title.casefold(),
        )
    )
    return candidates[:max_sources]


def load_documents_from_dataset(
    path: Path,
    terms: list[str],
    max_sources: int,
    country_filter: str = "",
    references: list[SongReference] | None = None,
) -> list[CorpusDocument]:
    """Load the curated JSONL in one sequential pass instead of many small file reads."""
    candidates: list[CorpusDocument] = []
    term_set = set(terms)
    references = references or []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            try:
                item = json.loads(raw_line)
            except json.JSONDecodeError as error:
                raise ValueError(f"invalid JSONL at {path}:{line_number}: {error.msg}") from error
            text = normalize_text(str(item.get("text", "")))
            if not text or any(marker in text.lower() for marker in INVALID_MARKERS):
                continue
            if not country_matches(str(item.get("country", "")), country_filter):
                continue
            artist = str(item.get("artist", "")).strip()
            title = str(item.get("title", "")).strip()
            reference_match = matches_reference(artist, title, references)
            token_counts = Counter(words(text))
            hits = sum(token_counts[term] for term in term_set)
            if hits or reference_match:
                candidates.append(CorpusDocument(
                    artist=artist,
                    title=title,
                    country=str(item.get("country", "")).strip(),
                    path=path,
                    text=text,
                    theme_hits=hits,
                    reference_match=reference_match,
                ))
    candidates.sort(
        key=lambda item: (
            0 if item.reference_match else 1,
            -item.theme_hits,
            item.artist.casefold(),
            item.title.casefold(),
        )
    )
    return candidates[:max_sources]


def lyric_lines(text: str) -> list[str]:
    result: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or SECTION_RE.match(line) or re.fullmatch(r"\[.*?]", line):
            continue
        line_words = words(line)
        if 2 <= len(line_words) <= 18 and len(line) <= 140:
            result.append(line)
    return result


def build_profile(theme: str, documents: list[CorpusDocument]) -> InspirationProfile:
    terms = set(theme_terms(theme))
    vocabulary: Counter[str] = Counter()
    endings: Counter[str] = Counter()
    vernacular: Counter[str] = Counter()
    countries: Counter[str] = Counter()
    line_lengths: list[int] = []

    for document in documents:
        if document.country:
            countries[document.country] += 1
        lines = lyric_lines(document.text)
        theme_indexes = {
            neighbor
            for index, line in enumerate(lines)
            if set(words(line)) & terms
            for neighbor in range(max(0, index - 1), min(len(lines), index + 2))
        }
        for index, line in enumerate(lines):
            line_words = words(line)
            line_lengths.append(len(line_words))
            if index not in theme_indexes:
                continue
            endings[line_words[-1]] += 1
            for token in line_words:
                if token in VERNACULAR_WORDS:
                    vernacular[token] += 1
                if (
                    token not in STOP_WORDS
                    and token not in PROFILE_NOISE_WORDS
                    and token not in VERNACULAR_WORDS
                    and token not in terms
                    and 3 <= len(token) <= 16
                ):
                    vocabulary[token] += 1

    median = round(statistics.median(line_lengths)) if line_lengths else 8
    return InspirationProfile(
        theme=theme,
        source_songs=len(documents),
        source_countries=[name for name, _ in countries.most_common(8)],
        median_words_per_line=max(5, min(12, median)),
        vocabulary=[word for word, count in vocabulary.most_common(40) if count >= 3][:18],
        rhyme_endings=[
            word for word, count in endings.most_common(40)
            if count >= 2 and len(word) > 2 and word not in PROFILE_NOISE_WORDS
        ][:12],
        vernacular=[word for word, count in vernacular.most_common(8) if count >= 2],
    )

def build_song_blueprint(profile: InspirationProfile, mood: str, seed: int) -> SongBlueprint:
    """Turn corpus statistics into a coherent song arc without exposing source lines."""
    rng = random.Random(seed)
    focus = re.split(r"[,;]", profile.theme)[0].strip().lower() or "love"
    plans = {
        "love": (
            ["a late ride home after a real conversation", "a quiet room after a crowded night", "a dawn walk before either person leaves"],
            ["both people are holding back what they mean", "trust has been damaged by silence", "the attraction is clear but the timing is uncertain"],
            ["one person stops performing and speaks plainly", "they choose patience over a dramatic promise", "a small gesture makes the feeling undeniable"],
            ["they agree to build something honest, one day at a time", "the relationship becomes a place of calm", "they leave the night with a clear commitment"],
            ["say it plain and stay", "come closer, no games", "hold this feeling steady"],
        ),
        "hope": (
            ["the first morning after a difficult season", "a bus ride toward a new start", "a familiar street seen with new eyes"],
            ["old pressure still follows the narrator", "the future feels larger than the current resources", "doubt keeps returning in private moments"],
            ["the narrator takes one concrete step forward", "a trusted voice reframes the setback", "the narrator chooses movement over fear"],
            ["the new direction feels earned rather than magical", "the narrator carries the lesson into tomorrow", "the chorus becomes a promise to keep going"],
            ["one more step into light", "we move before the fear", "tomorrow knows our name"],
        ),
        "dance": (
            ["the room changes when the rhythm begins", "friends arrive after a long week", "a city night opens onto a crowded floor"],
            ["the narrator is still carrying the week on their shoulders", "two people are unsure how to approach each other", "the crowd needs one moment to break open"],
            ["the bass gives everyone permission to let go", "one look turns into a shared movement", "the hook brings the whole room together"],
            ["the night ends with everyone lighter", "the connection outlasts the song", "the narrator leaves with the rhythm still present"],
            ["let the rhythm answer", "move close, feel free", "one more time together"],
        ),
    }
    scene, tension, turn, resolution, hook_concept = (rng.choice(values) for values in plans.get(focus, plans["love"]))
    anchors = profile.vocabulary[:]
    rng.shuffle(anchors)
    return SongBlueprint(
        focus=focus,
        scene=scene,
        tension=tension,
        turn=turn,
        resolution=resolution,
        hook_concept=hook_concept,
        lexical_anchors=anchors[:6],
        section_goals={
            "Verse 1": f"Establish {scene}; show the narrator rather than explaining the theme.",
            "Pre-Chorus": f"Increase the pressure: {tension}.",
            "Chorus": f"State one short hook around '{hook_concept}' and repeat it naturally.",
            "Verse 2": "Add a concrete consequence or detail that advances the story.",
            "Bridge": f"Deliver the emotional turn: {turn}.",
            "Final Chorus": f"Land the resolution: {resolution}.",
            "Outro": "Leave one simple final image; do not introduce a new idea.",
        },
    )


def build_source_map(documents: list[CorpusDocument], limit: int = 12) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for document in documents[:limit]:
        lines = lyric_lines(document.text)
        line_lengths = [len(words(line)) for line in lines]
        endings = Counter(words(line)[-1] for line in lines if words(line))
        entries.append({
            "artist": document.artist,
            "title": document.title,
            "country": document.country,
            "reference_selected": document.reference_match,
            "theme_hits": document.theme_hits,
            "line_count": len(lines),
            "median_words_per_line": round(statistics.median(line_lengths)) if line_lengths else 0,
            "common_endings": [word for word, _ in endings.most_common(5)],
        })
    return entries


def ollama_base_url(explicit_url: str) -> str:
    value = explicit_url or os.environ.get("OLLAMA_HOST", "127.0.0.1:11434")
    if not value.startswith(("http://", "https://")):
        value = "http://" + value
    return value.rstrip("/")


def ollama_request(base_url: str, endpoint: str, payload: dict[str, object] | None, timeout: int) -> dict[str, object]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url}{endpoint}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="GET" if data is None else "POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def choose_ollama_model(base_url: str, requested: str, timeout: int) -> str:
    if requested:
        return requested
    response = ollama_request(base_url, "/api/tags", None, timeout)
    model_names = [str(item.get("name", "")) for item in response.get("models", []) if isinstance(item, dict)]
    preferred = [name for name in model_names if not any(tag in name.lower() for tag in ("coder", "embed", "moondream"))]
    if preferred:
        return preferred[0]
    if model_names:
        return model_names[0]
    raise RuntimeError("Ollama is running, but no local models are installed")


def composition_prompt(profile: InspirationProfile, mood: str, line_target: int, blueprint: SongBlueprint | None = None, retry: bool = False) -> str:
    retry_note = (
        "A previous draft was too close to source wording. Recompose every section with entirely fresh phrasing."
        if retry else ""
    )
    plan_text = "No explicit plan supplied."
    if blueprint:
        plan_text = "\n".join(f"  - {section}: {goal}" for section, goal in blueprint.section_goals.items())
        if blueprint.lexical_anchors:
            plan_text += f"\n  - Optional lexical anchors: {', '.join(blueprint.lexical_anchors)}"
    return f"""Write one complete, release-ready original song.

Creative brief:
- Theme: {profile.theme}
- Mood and sound: {mood}
- Target: about {line_target} lyric lines, excluding section labels
- Structure: [Title], [Verse 1], [Pre-Chorus], [Chorus], [Verse 2], [Pre-Chorus], [Chorus], [Bridge], [Final Chorus], [Outro]
- Average line length: about {profile.median_words_per_line} words
- Corpus vocabulary signals: {', '.join(profile.vocabulary) or 'night, light, rhythm, home'}
- Common rhyme-ending signals: {', '.join(profile.rhyme_endings) or 'light, home, fire, rain'}
- Optional vernacular texture, used sparingly and naturally: {', '.join(profile.vernacular) or 'none'}
- Regional breadth behind the signals: {', '.join(profile.source_countries) or 'African pop'}

Requirements:
- Output only the song, beginning with [Title].
- Create a memorable chorus with one repeatable hook.
- Narrative plan (follow the sequence; do not repeat it verbatim):
{plan_text}
- Tell a clear emotional story that develops from verse 1 through the bridge.
- Keep the language singable, specific, and contemporary.
- Stay close to the corpus signals in diction, pacing, hook density, and vernacular texture.
- Favor direct, simple lines over unusual metaphors or sharp stylistic detours.
- Do not name or imitate any artist, title, or existing song.
- The signals above are aggregate statistics, not phrases to copy. Use wholly original wording.
- Do not explain the writing process.
{retry_note}""".strip()


def generate_with_ollama(
    profile: InspirationProfile,
    blueprint: SongBlueprint,
    mood: str,
    line_target: int,
    base_url: str,
    model: str,
    seed: int,
    timeout: int,
    temperature: float,
    top_p: float,
    retry: bool = False,
) -> str:
    response = ollama_request(base_url, "/api/generate", {
        "model": model,
        "prompt": composition_prompt(profile, mood, line_target, blueprint=blueprint, retry=retry),
        "stream": False,
        "options": {
            "seed": seed + int(retry),
            "temperature": temperature,
            "top_p": top_p,
            "num_predict": max(420, min(800, line_target * 14)),
        },
    }, timeout)
    text = normalize_text(str(response.get("response", "")))
    if not text:
        raise RuntimeError("Ollama returned an empty song")
    return text


def canonicalize_sections(song: str) -> str:
    """Normalize common model-produced Markdown headings to bracket labels."""
    output: list[str] = []
    label_pattern = re.compile(
        r"^\s*(?:#{1,4}\s*)?(?:\*\*|__)?"
        r"(title|verse(?:\s+\d+)?|pre[- ]chorus|chorus|bridge|final\s+chorus|outro)"
        r"(?:\*\*|__)?\s*:?[ \t]*(.*)$",
        re.I,
    )
    for raw_line in normalize_text(song).splitlines():
        match = label_pattern.match(raw_line)
        if not match:
            output.append(raw_line.rstrip())
            continue
        label = re.sub(r"\s+", " ", match.group(1).replace("-", " ").title())
        if label == "Pre Chorus":
            label = "Pre-Chorus"
        output.append(f"[{label}]")
        remainder = re.sub(r"^[*_:\s]+", "", match.group(2)).strip()
        if remainder:
            output.append(remainder)
    return "\n".join(output).strip()


def assess_draft_quality(song: str, profile: InspirationProfile, blueprint: SongBlueprint) -> DraftQualityReport:
    """Prefer drafts with a stable hook, natural line lengths, and low filler repetition."""
    sections: dict[str, list[str]] = {}
    active_section = ""
    for raw_line in song.splitlines():
        line = raw_line.strip()
        section_match = re.fullmatch(r"\[([^]]+)]", line)
        if section_match:
            active_section = section_match.group(1).casefold()
            sections.setdefault(active_section, [])
        elif line and active_section:
            sections.setdefault(active_section, []).append(line)

    lyric_lines = [line for lines in sections.values() for line in lines]
    lengths = [len(words(line)) for line in lyric_lines if words(line)]
    median_length = round(statistics.median(lengths)) if lengths else 0
    chorus_lines = sections.get("chorus", []) + sections.get("final chorus", [])
    hook_repetitions = max(Counter(normalized_line(line) for line in chorus_lines).values(), default=0)
    non_chorus = [
        normalized_line(line)
        for section, lines in sections.items()
        if "chorus" not in section and section != "outro"
        for line in lines
    ]
    repeated_non_chorus = sum(count - 1 for count in Counter(non_chorus).values() if count > 1)
    theme_hit_count = sum(1 for token in words(song) if token in set(theme_terms(profile.theme)))
    hook_tokens = [token for token in words(blueprint.hook_concept) if token not in STOP_WORDS]
    hook_signal = sum(1 for token in hook_tokens if token in words("\n".join(chorus_lines)))
    rhythm_penalty = min(18, abs(median_length - profile.median_words_per_line) * 3)
    score = 52.0
    score += min(16, hook_repetitions * 8)
    score += min(10, theme_hit_count * 2)
    score += min(8, hook_signal * 4)
    score -= rhythm_penalty
    score -= repeated_non_chorus * 8
    return DraftQualityReport(
        score=round(score, 2),
        lyric_lines=len(lyric_lines),
        hook_repetitions=hook_repetitions,
        theme_term_hits=theme_hit_count,
        median_words_per_line=median_length,
        repeated_non_chorus_lines=repeated_non_chorus,
    )
def offline_song(profile: InspirationProfile, mood: str, seed: int) -> str:
    """Produce a complete original fallback without copying corpus phrases."""
    rng = random.Random(seed)
    focus = re.split(r"[,;]", profile.theme)[0].strip().lower() or "love"
    dominant_country = profile.source_countries[0].casefold() if profile.source_countries else ""
    if dominant_country == "nigeria":
        title = rng.choice(["Lagos in My Chest", "Softly for the Night", "No Wahala for Love", "Your Fire Dey Show"])
        hook = rng.choice([
            f"Make I hold your {focus} tonight",
            "No wahala, stay with me tonight",
            "Your fire dey light my road tonight",
        ])
        sections = {
            "Verse 1": [
                "Danfo lights slide past the midnight lane",
                "Your soft hello cuts clean across my brain",
                "I drop the front, I no fit play again",
                "This kind feeling steady like warm rain",
                "Lagos is loud but your voice is clear",
                "One small smile and the whole room shift here",
                "No borrowed flex, no cinema design",
                "Just your real hand settling into mine",
            ],
            "Pre-Chorus": [
                "If the road long, make we take am slow",
                "If the bass drop, let the whole thing show",
                "Every small fear wan fade in the sound",
                "When you move near, I feel solid ground",
            ],
            "Chorus": [
                hook,
                "Hold me close till the sunrise enter",
                "Your light dey pull my whole heart center",
                hook,
                "No confusion when your eyes lock mine",
                "Everything rough starts to realign",
            ],
            "Verse 2": [
                "Morning breeze leans through the curtain rail",
                "Still your name sweet like a private tale",
                "We build patience from the things unsaid",
                "Small small hope turning gold instead",
                "I bring truth, no packaging, no show",
                "You bring peace to the places I no know",
                "If the whole town press, make it press no more",
                "What we get here worth defending for",
            ],
            "Bridge": [
                "No more running from the thing we know",
                "No more hiding where the cold wind blow",
                "Say it plain and let the pressure break",
                "You be the calm every storm can take",
                "Beat by beat, all the distance go",
                "Na your love make my full chest glow",
            ],
            "Final Chorus": [
                hook,
                "Hold me close till the sunrise enter",
                "Your light dey pull my whole heart center",
                hook,
                "No confusion when your eyes lock mine",
                "Everything rough starts to realign",
                "Stay till dawn make the whole sky know",
                f"Na this {focus} be the place I go",
            ],
            "Outro": [hook, "Softly now, make the last note glow", hook],
        }
    else:
        titles = ["Signal in the Rain", "Where the Night Opens", "Closer Than the Morning", "Carry the Light"]
        title = rng.choice(titles)
        hook = f"Keep the {focus} on, keep the {focus} on"
        sections = {
            "Verse 1": [
                "Streetlights lean across the windowpane",
                "Your quiet voice comes running through the rain",
                "I left my pride beside the open door",
                "I know what all this waiting has been for",
                "The city turns, but I can feel you near",
                "A steady pulse is louder than the fear",
                "No borrowed promise, no convenient sign",
                "Just your honest hand reaching into mine",
            ],
            "Pre-Chorus": [
                "If the road bends, I will learn the way",
                "If the dark falls, I will choose to stay",
                "Let every doubt dissolve into the drum",
                "I hear tomorrow calling us to come",
            ],
            "Chorus": [
                hook,
                "Even when the whole wide sky goes black",
                "Keep the fire warm, I am coming back",
                hook,
                "Every little heartbeat knows the route",
                "We can turn the silence inside out",
            ],
            "Verse 2": [
                "Morning finds our shadows on the wall",
                "Not every answer has to come at all",
                "We made a language out of patient hands",
                "A little faith that finally understands",
                "I bring the truth, not diamonds for display",
                "You bring the courage I misplaced halfway",
                "Whatever weather gathers at the door",
                "We know exactly what we are fighting for",
            ],
            "Bridge": [
                "No more running circles round the feeling",
                "No more hiding cracks that need the healing",
                "Name the fear and let it lose its power",
                "We are not the storm, we are the shelter",
                "Beat by beat, the distance becomes small",
                "I choose you clearly, after all",
            ],
            "Final Chorus": [
                hook,
                "Even when the whole wide sky goes black",
                "Keep the fire warm, I am coming back",
                hook,
                "Every little heartbeat knows the route",
                "We can turn the silence inside out",
                "Hold it till the morning answers true",
                f"All this {focus} keeps leading me to you",
            ],
            "Outro": [hook, "Let the last note carry us home", hook],
        }
    order = ["Verse 1", "Pre-Chorus", "Chorus", "Verse 2", "Pre-Chorus", "Chorus", "Bridge", "Final Chorus", "Outro"]
    output = ["[Title]", title]
    for section in order:
        output.extend(["", f"[{section}]", *sections[section]])
    return "\n".join(output)


def title_from_line(line: str) -> str:
    tokens = [token for token in words(line) if token not in STOP_WORDS][:5]
    if not tokens:
        return "New Song"
    return " ".join(token.capitalize() for token in tokens)


def collect_sourced_lines(documents: list[CorpusDocument], theme: str) -> list[SourcedLine]:
    terms = set(theme_terms(theme))
    seen: set[str] = set()
    sourced: list[SourcedLine] = []
    for document in documents:
        for raw_line in lyric_lines(document.text):
            normalized = normalized_line(raw_line)
            if normalized in seen:
                continue
            line_words = words(raw_line)
            if not 4 <= len(line_words) <= 12:
                continue
            seen.add(normalized)
            term_hits = sum(1 for token in line_words if token in terms)
            score = term_hits * 8
            if document.reference_match:
                score += 5
            if 5 <= len(line_words) <= 8:
                score += 2
            if any(token in VERNACULAR_WORDS for token in line_words):
                score += 1
            sourced.append(SourcedLine(
                text=raw_line,
                artist=document.artist,
                title=document.title,
                country=document.country,
                score=score,
                reference_match=document.reference_match,
            ))
    sourced.sort(
        key=lambda item: (
            0 if item.reference_match else 1,
            -item.score,
            item.artist.casefold(),
            item.title.casefold(),
            item.text.casefold(),
        )
    )
    return sourced


def choose_sourced_lines(
    pool: list[SourcedLine],
    count: int,
    rng: random.Random,
    used_lines: set[str],
) -> list[SourcedLine]:
    selected: list[SourcedLine] = []
    used_songs: set[tuple[str, str]] = set()
    candidates = pool[:]
    rng.shuffle(candidates)
    candidates.sort(
        key=lambda item: (
            0 if item.reference_match else 1,
            item.artist.casefold(),
            item.title.casefold(),
            -item.score,
        )
    )
    for line in sorted(candidates, key=lambda item: (-item.score, rng.random())):
        normalized = normalized_line(line.text)
        song_key = (line.artist, line.title)
        if normalized in used_lines or song_key in used_songs:
            continue
        selected.append(line)
        used_lines.add(normalized)
        used_songs.add(song_key)
        if len(selected) == count:
            return selected
    for line in sorted(candidates, key=lambda item: (-item.score, rng.random())):
        normalized = normalized_line(line.text)
        if normalized in used_lines:
            continue
        selected.append(line)
        used_lines.add(normalized)
        if len(selected) == count:
            return selected
    raise ValueError(f"not enough reusable lyric lines to fill section of {count} lines")


def reuse_lines_song(theme: str, documents: list[CorpusDocument], seed: int) -> tuple[str, list[dict[str, object]]]:
    rng = random.Random(seed)
    pool = collect_sourced_lines(documents, theme)
    if len(pool) < 24:
        raise ValueError("not enough reusable lyric lines in the current corpus slice")

    used_lines: set[str] = set()
    section_sizes = {
        "Verse 1": 8,
        "Pre-Chorus": 4,
        "Chorus": 6,
        "Verse 2": 8,
        "Bridge": 6,
        "Final Chorus": 8,
        "Outro": 3,
    }
    chosen: dict[str, list[SourcedLine]] = {}
    for section, size in section_sizes.items():
        chosen[section] = choose_sourced_lines(pool, size, rng, used_lines)

    title_source = next((line for line in pool if line.reference_match), pool[0])
    title = title_from_line(title_source.text)
    order = ["Verse 1", "Pre-Chorus", "Chorus", "Verse 2", "Pre-Chorus", "Chorus", "Bridge", "Final Chorus", "Outro"]
    output = ["[Title]", title]
    line_sources: list[dict[str, object]] = []
    for section in order:
        output.extend(["", f"[{section}]"])
        for line in chosen[section]:
            output.append(line.text)
            line_sources.append({
                "section": section,
                "line": line.text,
                "artist": line.artist,
                "title": line.title,
                "country": line.country,
                "reference_selected": line.reference_match,
            })
    return "\n".join(output), line_sources


def normalized_line(line: str) -> str:
    return " ".join(words(line))


def ngrams(tokens: list[str], size: int) -> set[tuple[str, ...]]:
    if len(tokens) < size:
        return set()
    return {tuple(tokens[index:index + size]) for index in range(len(tokens) - size + 1)}


def check_originality(song: str, documents: list[CorpusDocument], ngram_size: int = 7) -> OriginalityReport:
    source_lines: set[str] = set()
    source_ngrams: set[tuple[str, ...]] = set()
    for document in documents:
        for line in lyric_lines(document.text):
            normalized = normalized_line(line)
            if len(normalized.split()) >= 4:
                source_lines.add(normalized)
        source_ngrams.update(ngrams(words(document.text), ngram_size))

    generated_lines = {
        normalized_line(line) for line in song.splitlines()
        if line.strip() and not SECTION_RE.match(line.strip()) and not line.lstrip().startswith("[")
    }
    generated_tokens = words(song)
    return OriginalityReport(
        exact_source_lines=len(generated_lines & source_lines),
        overlapping_ngrams=len(ngrams(generated_tokens, ngram_size) & source_ngrams),
        ngram_size=ngram_size,
    )


def validate_structure(song: str) -> None:
    lowered = song.lower()
    required = ("[title]", "[verse 1]", "[chorus]", "[verse 2]", "[bridge]", "[outro]")
    missing = [section for section in required if section not in lowered]
    if missing:
        raise ValueError(f"generated song is missing required sections: {', '.join(missing)}")
    lyric_count = sum(1 for line in song.splitlines() if line.strip() and not line.lstrip().startswith("["))
    if lyric_count < 24:
        raise ValueError(f"generated song is too short ({lyric_count} lyric lines)")


def write_metadata(
    path: Path,
    profile: InspirationProfile,
    blueprint: SongBlueprint,
    report: OriginalityReport,
    quality: DraftQualityReport,
    backend: str,
    model: str,
    documents: list[CorpusDocument],
    allow_overlap: bool,
    line_sources: list[dict[str, object]] | None = None,
) -> None:
    metadata_path = path.with_suffix(".json")
    metadata_path.write_text(json.dumps({
        "backend": backend,
        "model": model or None,
        "allow_overlap": allow_overlap,
        "profile": asdict(profile),
        "blueprint": asdict(blueprint),
        "quality": asdict(quality),
        "source_map": build_source_map(documents),
        "line_sources": line_sources or [],
        "originality": {**asdict(report), "passed": report.passed},
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def write_map(path: Path, profile: InspirationProfile, documents: list[CorpusDocument]) -> None:
    path.write_text(json.dumps({
        "profile": asdict(profile),
        "source_map": build_source_map(documents, limit=max(12, min(40, len(documents)))),
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate an original song from aggregate corpus signals.")
    parser.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    parser.add_argument("--lyrics-root", default=str(DEFAULT_LYRICS_ROOT))
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET), help="Curated JSONL dataset; falls back to catalog files.")
    parser.add_argument("--theme", default="love", help="Theme or comma-separated concepts.")
    parser.add_argument("--country", default="", help="Limit the inspiration corpus to one country, for example Nigeria.")
    parser.add_argument(
        "--reference-song",
        action="append",
        default=[],
        help="Anchor on specific songs. Repeatable. Use 'Artist - Title', 'Artist::Title', or just 'Title'.",
    )
    parser.add_argument(
        "--reference-only",
        action="store_true",
        help="When reference songs are provided, build the profile from those matched songs only.",
    )
    parser.add_argument("--mood", default="warm, nocturnal Afropop with emotional lift")
    parser.add_argument("--backend", choices=("auto", "ollama", "offline"), default="auto")
    parser.add_argument("--model", default="", help="Ollama model name; auto-selects a non-coder model by default.")
    parser.add_argument("--ollama-url", default="", help="Defaults to OLLAMA_HOST or http://127.0.0.1:11434.")
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.35,
        help="Neural sampling temperature. Lower values stay closer to the corpus profile; practical range is usually 0.2-0.8.",
    )
    parser.add_argument(
        "--top-p",
        type=float,
        default=0.82,
        help="Neural nucleus sampling cutoff. Lower values reduce drift.",
    )
    parser.add_argument("--out", default="")
    parser.add_argument("--seed", type=int, default=1337)
    parser.add_argument("--lines", type=int, default=44)
    parser.add_argument("--max-sources", type=int, default=250)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--map-only", action="store_true", help="Write the abstract source-song map and exit.")
    parser.add_argument("--map-out", default="", help="Path for the source-song map JSON.")
    parser.add_argument(
        "--reuse-lines",
        action="store_true",
        help="Experimental mode: build the song from exact lyric lines in the selected corpus slice.",
    )
    parser.add_argument(
        "--allow-overlap",
        action="store_true",
        help="Experimental mode: allow reused source lines and long n-gram overlap instead of rejecting the draft.",
    )
    parser.add_argument("--no-metadata", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    references = parse_song_references(args.reference_song)
    dataset_path = Path(args.dataset)
    if dataset_path.is_file():
        documents = load_documents_from_dataset(
            dataset_path,
            theme_terms(args.theme),
            args.max_sources,
            country_filter=args.country,
            references=references,
        )
    else:
        rows = read_catalog(Path(args.catalog))
        documents = load_documents(
            rows,
            Path(args.lyrics_root),
            theme_terms(args.theme),
            args.max_sources,
            country_filter=args.country,
            references=references,
        )
    if not documents:
        scope = f" and country: {args.country}" if args.country else ""
        print(f"No curated corpus songs matched theme: {args.theme}{scope}", file=sys.stderr)
        return 1
    profile = build_profile(args.theme, documents)
    if references:
        matched_refs = {
            (normalize_match_key(document.artist), normalize_match_key(document.title))
            for document in documents if document.reference_match
        }
        missing = [
            reference for reference in references
            if (normalize_match_key(reference.artist), normalize_match_key(reference.title)) not in matched_refs
            and not (not reference.artist and any(
                normalize_match_key(document.title) == normalize_match_key(reference.title) and document.reference_match
                for document in documents
            ))
        ]
        if missing:
            missing_labels = [f"{item.artist} - {item.title}".strip(" -") for item in missing]
            print(f"Reference songs not found in current corpus slice: {', '.join(missing_labels)}", file=sys.stderr)
            return 1
        if args.reference_only:
            documents = [document for document in documents if document.reference_match]
            if not documents:
                print("Reference-only mode selected, but no reference songs matched the current corpus slice.", file=sys.stderr)
                return 1
            profile = build_profile(args.theme, documents)
    blueprint = build_song_blueprint(profile, args.mood, args.seed)
    if args.map_only:
        map_path = Path(args.map_out) if args.map_out else DEFAULT_OUT_DIR / f"{safe_filename(args.theme)}_song_map.json"
        if not map_path.is_absolute():
            map_path = ROOT / map_path
        map_path.parent.mkdir(parents=True, exist_ok=True)
        write_map(map_path, profile, documents)
        try:
            display_map_path = map_path.relative_to(ROOT)
        except ValueError:
            display_map_path = map_path
        print(f"Source-song map written to {display_map_path}")
        print(f"Corpus profile: {profile.source_songs} songs across {len(profile.source_countries)} countries")
        return 0

    backend = "offline"
    model = ""
    song = ""
    line_sources: list[dict[str, object]] = []
    allow_overlap = args.allow_overlap or args.reuse_lines
    if args.reuse_lines:
        song, line_sources = reuse_lines_song(args.theme, documents, args.seed)
        backend = "reuse-lines"

    if not song and args.backend in {"auto", "ollama"}:
        try:
            base_url = ollama_base_url(args.ollama_url)
            model = choose_ollama_model(base_url, args.model, min(args.timeout, 30))
            song = canonicalize_sections(
                generate_with_ollama(
                    profile,
                    blueprint,
                    args.mood,
                    args.lines,
                    base_url,
                    model,
                    args.seed,
                    args.timeout,
                    args.temperature,
                    args.top_p,
                )
            )
            backend = "ollama"
        except (OSError, RuntimeError, ValueError, urllib.error.URLError) as error:
            if args.backend == "ollama":
                print(f"Ollama generation failed: {error}", file=sys.stderr)
                return 1
            print(f"Ollama unavailable; using offline composer: {error}", file=sys.stderr)

    if not song:
        song = offline_song(profile, args.mood, args.seed)

    try:
        validate_structure(song)
    except ValueError as error:
        if backend == "ollama" and args.backend == "auto":
            print(f"Neural draft rejected; using offline composer: {error}", file=sys.stderr)
            backend, model = "offline", ""
            song = offline_song(profile, args.mood, args.seed)
            line_sources = []
            validate_structure(song)
        else:
            print(str(error), file=sys.stderr)
            return 1

    report = check_originality(song, documents)
    if not report.passed and backend == "ollama" and not allow_overlap:
        base_url = ollama_base_url(args.ollama_url)
        try:
            revised = canonicalize_sections(
                generate_with_ollama(
                    profile,
                    blueprint,
                    args.mood,
                    args.lines,
                    base_url,
                    model,
                    args.seed,
                    args.timeout,
                    args.temperature,
                    args.top_p,
                    retry=True,
                )
            )
            validate_structure(revised)
            revised_report = check_originality(revised, documents)
            if revised_report.passed:
                song, report = revised, revised_report
        except (OSError, RuntimeError, ValueError, urllib.error.URLError):
            pass

    quality = assess_draft_quality(song, profile, blueprint)
    if not report.passed and not allow_overlap:
        print(
            f"Song rejected by originality check: {report.exact_source_lines} exact lines, "
            f"{report.overlapping_ngrams} overlapping {report.ngram_size}-grams.",
            file=sys.stderr,
        )
        return 1

    out_path = Path(args.out) if args.out else DEFAULT_OUT_DIR / f"{safe_filename(args.theme)}_song.txt"
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(song.rstrip() + "\n", encoding="utf-8")
    if not args.no_metadata:
        write_metadata(out_path, profile, blueprint, report, quality, backend, model, documents, allow_overlap, line_sources)

    try:
        display_path = out_path.relative_to(ROOT)
    except ValueError:
        display_path = out_path
    print(f"Generated song written to {display_path}")
    print(f"Backend: {backend}{f' ({model})' if model else ''}")
    print(f"Corpus profile: {profile.source_songs} songs across {len(profile.source_countries)} countries")
    originality_status = "passed" if report.passed else "allowed overlap"
    print(f"Draft quality: {quality.score} (hook repeats: {quality.hook_repetitions}, non-chorus repeats: {quality.repeated_non_chorus_lines})")
    print(
        f"Originality: {originality_status} ({report.exact_source_lines} exact lines, "
        f"{report.overlapping_ngrams} overlapping {report.ngram_size}-grams)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
