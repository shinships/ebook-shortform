import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ebook_translator.core.episode_naming import (
    build_episode_display_title,
    build_episode_file_stem,
    clean_video_title,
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


class CleanVideoTitleTests(unittest.TestCase):
    def test_series_prefix_and_author_suffix_with_curly_quotes(self) -> None:
        self.assertEqual(
            clean_video_title(
                'Last Lecture Series: “How to Win Without Crushing Your Soul” - Graham Weaver'
            ),
            "How to Win Without Crushing Your Soul",
        )

    def test_series_prefix_and_pipe_author_suffix(self) -> None:
        self.assertEqual(
            clean_video_title("Essentials: How to Access Your Creativity | Rick Rubin"),
            "How to Access Your Creativity",
        )

    def test_no_prefix_or_suffix_unchanged(self) -> None:
        self.assertEqual(
            clean_video_title("How to Win Without Crushing Your Soul"),
            "How to Win Without Crushing Your Soul",
        )

    def test_author_suffix_with_hyphenated_name_still_stripped(self) -> None:
        self.assertEqual(
            clean_video_title("Using AI to Increase Your Intelligence & Enrich Humanity - Dr. Fei-Fei Li"),
            "Using AI to Increase Your Intelligence & Enrich Humanity",
        )

    def test_hyphen_inside_word_not_treated_as_suffix(self) -> None:
        self.assertEqual(clean_video_title("Up-to-date AI Strategy"), "Up-to-date AI Strategy")

    def test_time_like_colon_not_over_trimmed_when_short_remainder(self) -> None:
        # Phần sau ':' quá ngắn (<3 ký tự) -> không cắt, coi như không phải nhãn series.
        self.assertEqual(clean_video_title("Ep 5: AI"), "Ep 5: AI")

    def test_only_dash_suffix_no_prefix(self) -> None:
        self.assertEqual(clean_video_title("Deep Work Explained - Cal Newport"), "Deep Work Explained")

    def test_only_colon_prefix_no_suffix(self) -> None:
        self.assertEqual(clean_video_title("Essentials: How to Access Your Creativity"), "How to Access Your Creativity")

    def test_empty_and_none(self) -> None:
        self.assertEqual(clean_video_title(""), "")
        self.assertEqual(clean_video_title(None), "")

    def test_file_stem_and_display_title_use_cleaned_video_title(self) -> None:
        title = 'Last Lecture Series: “How to Win Without Crushing Your Soul” - Graham Weaver'
        self.assertEqual(
            build_episode_display_title(title),
            "How to Win Without Crushing Your Soul",
        )
        self.assertEqual(
            build_episode_file_stem(title),
            "How_to_Win_Without_Crushing_Your_Soul",
        )

        title2 = "Essentials: How to Access Your Creativity | Rick Rubin"
        self.assertEqual(build_episode_display_title(title2), "How to Access Your Creativity")
        self.assertEqual(build_episode_file_stem(title2), "How_to_Access_Your_Creativity")


class BotPodcastTitleTests(unittest.TestCase):
    def test_original_video_title_and_part_only(self) -> None:
        # "No.1 Performance Psychologist:" đọc như nhãn series (>60 ký tự sẽ KHÔNG
        # bị cắt, nhưng chuỗi này ngắn hơn 60 nên colon-prefix vẫn bị cắt theo quy
        # ước mới — đây là hành vi CHỦ Ý (chốt 24/09/2026), không phải hồi quy.
        video_title = "No.1 Performance Psychologist: The Secret to High Performance and Excellence"
        cleaned = "The Secret to High Performance and Excellence"
        self.assertEqual(
            build_episode_display_title(video_title, part_name="p2"),
            cleaned + " - p2",
        )
        self.assertNotIn("Đoạn", build_episode_file_stem(video_title))

    def test_exact_stem_markdown_overrides_segment_prefix(self) -> None:
        import tempfile
        from pathlib import Path
        from ebook_translator.core.podcast_rss import clean_episode_title

        title = "The Secret to High Performance and Excellence - p2"
        with tempfile.TemporaryDirectory() as d:
            mp3 = Path(d) / "Đoạn_0004_hết_No1_Performance_Psychologist_phan_02.mp3"
            mp3.with_suffix(".md").write_text(f"# {title}\n", encoding="utf-8")
            self.assertEqual(clean_episode_title(mp3.stem, mp3), title)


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

    def test_part_only_omits_chapter(self) -> None:
        self.assertEqual(
            build_episode_display_title("AI Money", "8-13", "p2", include_chapter=False),
            "AI Money - p2",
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

    def test_part_only_file_stem_omits_chapter(self) -> None:
        self.assertEqual(
            build_episode_file_stem("AI Money", "8-13", "p2", include_chapter=False),
            "AI_Money_p2",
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
