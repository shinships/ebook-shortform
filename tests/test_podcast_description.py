"""Caption podcast dùng mô tả ngắn thay cho hashtag."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ebook_translator.core.podcast_rss import (
    description_line,
    episode_description,
    short_description,
    write_episode_notes,
)


class ShortDescriptionTests(unittest.TestCase):
    def test_keeps_short_text_and_strips_markup(self) -> None:
        self.assertEqual(short_description("**AI** thay đổi công việc. #ai #tech"), "AI thay đổi công việc.")

    def test_cuts_on_sentence_boundary(self) -> None:
        text = "Câu một khá dài về trí tuệ nhân tạo. " * 10
        out = short_description(text, max_chars=80)
        self.assertLessEqual(len(out), 80)
        self.assertTrue(out.endswith("."))

    def test_cuts_long_sentence_with_ellipsis(self) -> None:
        out = short_description("chữ " * 100, max_chars=50)
        self.assertLessEqual(len(out), 50)
        self.assertTrue(out.endswith("…"))

    def test_description_line_escapes_html(self) -> None:
        self.assertEqual(description_line("A < B & C"), "📝 A &lt; B &amp; C")
        self.assertEqual(description_line("  "), "")


class EpisodeDescriptionTests(unittest.TestCase):
    def test_prefers_notes_summary_over_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = Path(tmp) / "ep.mp3"
            self.assertEqual(episode_description(mp3, fallback="Dự phòng"), "Dự phòng")
            write_episode_notes(mp3, summary="Tóm tắt nội dung tập.")
            self.assertEqual(episode_description(mp3, fallback="Dự phòng"), "Tóm tắt nội dung tập.")


if __name__ == "__main__":
    unittest.main()
