import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "generate_song.py"
SPEC = importlib.util.spec_from_file_location("generate_song", SCRIPT)
generate_song = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = generate_song
assert SPEC.loader is not None
SPEC.loader.exec_module(generate_song)


class GenerateSongTests(unittest.TestCase):
    def setUp(self):
        self.documents = [
            generate_song.CorpusDocument(
                artist="Test Artist",
                title="Test Song",
                country="Nigeria",
                path=Path("test.txt"),
                text=(
                    "Love carries a bright rhythm tonight\n"
                    "My heart follows the road into morning\n"
                    "We dance until the city opens wide\n"
                    "Love answers softly when the rain arrives\n"
                ),
                theme_hits=2,
            )
        ]

    def test_profile_contains_only_aggregate_signals(self):
        profile = generate_song.build_profile("love", self.documents)
        self.assertEqual(profile.source_songs, 1)
        self.assertEqual(profile.source_countries, ["Nigeria"])
        self.assertGreaterEqual(profile.median_words_per_line, 5)
        self.assertNotIn("love", profile.vocabulary)

    def test_offline_song_is_complete_and_original(self):
        profile = generate_song.build_profile("love", self.documents)
        song = generate_song.offline_song(profile, "warm", 7)
        generate_song.validate_structure(song)
        report = generate_song.check_originality(song, self.documents)
        self.assertTrue(report.passed)

    def test_originality_finds_source_line(self):
        profile = generate_song.build_profile("love", self.documents)
        copied = generate_song.offline_song(profile, "warm", 7).replace(
            "Danfo lights slide past the midnight lane",
            "Love carries a bright rhythm tonight",
        )
        report = generate_song.check_originality(copied, self.documents)
        self.assertEqual(report.exact_source_lines, 1)
        self.assertFalse(report.passed)

    def test_curated_jsonl_loader_filters_by_theme(self):
        records = [
            {"artist": "A", "title": "Love Tune", "country": "Ghana", "text": "Love arrives in the morning light"},
            {"artist": "B", "title": "Work Tune", "country": "Kenya", "text": "We carry the harvest home"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dataset.jsonl"
            path.write_text("".join(json.dumps(item) + "\n" for item in records), encoding="utf-8")
            documents = generate_song.load_documents_from_dataset(path, ["love"], 10)
        self.assertEqual([(item.artist, item.theme_hits) for item in documents], [("A", 1)])

    def test_curated_jsonl_loader_filters_by_country(self):
        records = [
            {"artist": "A", "title": "Love Tune", "country": "Nigeria", "text": "Love arrives in the morning light"},
            {"artist": "B", "title": "Love Tune Too", "country": "Ghana", "text": "Love arrives beside the ocean"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dataset.jsonl"
            path.write_text("".join(json.dumps(item) + "\n" for item in records), encoding="utf-8")
            documents = generate_song.load_documents_from_dataset(path, ["love"], 10, country_filter="Nigeria")
        self.assertEqual([item.country for item in documents], ["Nigeria"])

    def test_reference_song_can_be_loaded_without_theme_hit(self):
        records = [
            {"artist": "A", "title": "Anchor Song", "country": "Nigeria", "text": "Steady rhythm in the evening glow"},
            {"artist": "B", "title": "Love Tune", "country": "Nigeria", "text": "Love arrives in the morning light"},
        ]
        references = generate_song.parse_song_references(["A - Anchor Song"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dataset.jsonl"
            path.write_text("".join(json.dumps(item) + "\n" for item in records), encoding="utf-8")
            documents = generate_song.load_documents_from_dataset(path, ["love"], 10, country_filter="Nigeria", references=references)
        self.assertEqual([(item.artist, item.title, item.reference_match) for item in documents[:1]], [("A", "Anchor Song", True)])

    def test_source_map_marks_reference_selection(self):
        mapped = generate_song.CorpusDocument(
            artist="Mapped Artist",
            title="Mapped Song",
            country="Nigeria",
            path=Path("mapped.txt"),
            text="Hold me close tonight\nLet the rhythm settle slow\n",
            theme_hits=0,
            reference_match=True,
        )
        source_map = generate_song.build_source_map([mapped])
        self.assertEqual(source_map[0]["reference_selected"], True)
        self.assertEqual(source_map[0]["artist"], "Mapped Artist")

    def test_theme_terms_split_unknown_phrase(self):
        self.assertEqual(generate_song.theme_terms("new life"), ["new", "life"])

    def test_reuse_lines_song_builds_from_sources(self):
        documents = []
        tags = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"]
        for index in range(6):
            documents.append(generate_song.CorpusDocument(
                artist=f"Artist {index}",
                title=f"Song {index}",
                country="Nigeria",
                path=Path(f"song_{index}.txt"),
                text="\n".join([
                    f"New day open the gate for me {tags[index]}",
                    f"I carry my name with a different fire {tags[index]}",
                    f"No more looking back at the old street {tags[index]}",
                    f"Morning light dey sit inside my chest {tags[index]}",
                    f"I step outside and the road answer soft {tags[index]}",
                    f"Every small scar turn lesson for my hand {tags[index]}",
                    f"The whole sky clear when I breathe again {tags[index]}",
                    f"Tomorrow stand up and call me forward {tags[index]}",
                ]),
                theme_hits=4,
                reference_match=(index == 0),
            ))
        song, line_sources = generate_song.reuse_lines_song("new life,hope", documents, seed=7)
        generate_song.validate_structure(song)
        self.assertGreaterEqual(len(line_sources), 40)
        self.assertTrue(any(item["reference_selected"] for item in line_sources))
        self.assertIn("New day open the gate for me alpha", song)

    def test_blueprint_is_deterministic_and_quality_rewards_a_repeated_hook(self):
        profile = generate_song.build_profile("love", self.documents)
        first = generate_song.build_song_blueprint(profile, "warm", 11)
        second = generate_song.build_song_blueprint(profile, "warm", 11)
        self.assertEqual(first, second)
        song = generate_song.offline_song(profile, "warm", 11)
        quality = generate_song.assess_draft_quality(song, profile, first)
        self.assertGreaterEqual(quality.hook_repetitions, 2)
        self.assertGreater(quality.score, 50)

    def test_markdown_sections_are_canonicalized(self):
        song = "**Title:** New Light\n\n## Verse 1\nFirst line\n\nPre Chorus:\nLift\n\nFinal Chorus:\nHome"
        result = generate_song.canonicalize_sections(song)
        self.assertIn("[Title]\nNew Light", result)
        self.assertIn("[Verse 1]", result)
        self.assertIn("[Pre-Chorus]", result)
        self.assertIn("[Final Chorus]", result)


if __name__ == "__main__":
    unittest.main()
