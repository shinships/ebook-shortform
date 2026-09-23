import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ebook_translator.core.episode_naming import (
    build_episode_display_title,
    build_episode_file_stem,
    format_chapter_label,
    format_episode_split_label,
    format_part_label,
    slugify_english,
)


class FormatChapterLabelTests(unittest.TestCase):
    def test_single_range(self) -> None:
        self.assertEqual(format_chapter_label("1-7"), "ch1-7")

    def test_multi_range_with_comma(self) -> None:
        self.assertEqual(format_chapter_label("6-8,10-12"), "ch6-8_10-12")

    def test_single_number(self) -> None:
        self.assertEqual(format_chapter_label("13"), "ch13")

    def test_empty(self) -> None:
        self.assertEqual(format_chapter_label(""), "")
        self.assertEqual(format_chapter_label(None), "")


class FormatPartLabelTests(unittest.TestCase):
    def test_phan_with_number(self) -> None:
        self.assertEqual(format_part_label("Phần 1"), "p1")

    def test_phan_with_trailing_timerange(self) -> None:
        self.assertEqual(format_part_label("Phần 2 (01:42:45 - Hết)"), "p2")

    def test_part_english(self) -> None:
        self.assertEqual(format_part_label("Part 3"), "p3")

    def test_phan_word_number(self) -> None:
        self.assertEqual(format_part_label("Phần Một"), "p1")

    def test_empty(self) -> None:
        self.assertEqual(format_part_label(""), "")
        self.assertEqual(format_part_label(None), "")

    def test_no_number_no_guess(self) -> None:
        self.assertEqual(format_part_label("Tập đặc biệt"), "")


class SlugifyEnglishTests(unittest.TestCase):
    def test_basic(self) -> None:
        self.assertEqual(slugify_english("I Did It 8 Times"), "I_Did_It_8_Times")

    def test_punctuation_removed(self) -> None:
        self.assertEqual(slugify_english("Why I Quit: My Story!"), "Why_I_Quit_My_Story")

    def test_max_len(self) -> None:
        self.assertEqual(len(slugify_english("a " * 100, max_len=10)), 10)


class FormatEpisodeSplitLabelTests(unittest.TestCase):
    def test_single_episode_no_label(self) -> None:
        self.assertEqual(format_episode_split_label(1, 1), "")
        self.assertEqual(format_episode_split_label(None, None), "")

    def test_multi_episode_label(self) -> None:
        self.assertEqual(format_episode_split_label(2, 3), "e2")


class BuildEpisodeDisplayTitleTests(unittest.TestCase):
    def test_full_example(self) -> None:
        self.assertEqual(
            build_episode_display_title("I Did It 8 Times", "1-7", "Phần 1"),
            "I Did It 8 Times - ch1-7 - p1",
        )

    def test_with_episode_split(self) -> None:
        self.assertEqual(
            build_episode_display_title("I Did It 8 Times", "1-7", "Phần 1", 2, 3),
            "I Did It 8 Times - ch1-7 - p1 - e2",
        )

    def test_no_chapter(self) -> None:
        self.assertEqual(
            build_episode_display_title("Some Title", None, "Phần 1"),
            "Some Title - p1",
        )

    def test_no_part(self) -> None:
        self.assertEqual(
            build_episode_display_title("Some Title", "1-7", None),
            "Some Title - ch1-7",
        )

    def test_title_only(self) -> None:
        self.assertEqual(build_episode_display_title("Some Title"), "Some Title")


class BuildEpisodeFileStemTests(unittest.TestCase):
    def test_full_example(self) -> None:
        self.assertEqual(
            build_episode_file_stem("I Did It 8 Times", "1-7", "Phần 1"),
            "I_Did_It_8_Times_ch1-7_p1",
        )

    def test_no_labels(self) -> None:
        self.assertEqual(build_episode_file_stem("Some Title"), "Some_Title")

    def test_with_episode_split(self) -> None:
        self.assertEqual(
            build_episode_file_stem("I Did It 8 Times", "1-7", "Phần 1", 2, 3),
            "I_Did_It_8_Times_ch1-7_p1_e2",
        )


if __name__ == "__main__":
    unittest.main()
