"""Regression tests: ArticleContent.safe_stem dùng video_title đã cắt gọn
(clean_video_title) thay vì self.title thô, tránh rò rỉ nhãn phân đoạn kiểu
"[Đoạn 0004-hết] ..." vào tên file audio đơn giọng (chốt 24/09/2026).
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ebook_translator.core.article import ArticleContent


def make_article(**overrides) -> ArticleContent:
    defaults = dict(
        url="https://youtube.com/watch?v=x",
        title="placeholder",
        author="Author",
        domain="youtube.com",
        publish_date="",
        text="body",
        html="",
        word_count=10,
    )
    defaults.update(overrides)
    return ArticleContent(**defaults)


class SafeStemVideoTitleCleanupTests(unittest.TestCase):
    def test_segment_bracket_prefix_dropped_via_video_title(self) -> None:
        article = make_article(
            title="[Đoạn 0004-hết] No.1 Performance Psychologist: The Secret to High Performance and Excellence",
            video_title="No.1 Performance Psychologist: The Secret to High Performance and Excellence",
        )
        self.assertNotIn("Đoạn", article.safe_stem)
        self.assertEqual(article.safe_stem, "The_Secret_to_High_Performance_and_Excellence_youtubecom")

    def test_pipe_author_suffix_stripped(self) -> None:
        article = make_article(
            title="Essentials: How to Access Your Creativity | Rick Rubin",
            video_title="Essentials: How to Access Your Creativity | Rick Rubin",
        )
        self.assertEqual(article.safe_stem, "How_to_Access_Your_Creativity_youtubecom")

    def test_non_video_article_uses_title_unchanged(self) -> None:
        article = make_article(
            url="https://example.com/a",
            title="Some regular web article title here",
            domain="example.com",
            video_title=None,
        )
        self.assertEqual(article.safe_stem, "Some_regular_web_article_title_here_examplecom")

    def test_chapter_stem_unaffected_by_video_title_cleanup(self) -> None:
        article = make_article(
            title="[Chương 3] Anything",
            video_title="Full Video Title - Some Author",
            chapter_title="Chapter Three: Deep Focus",
            chapter_index=3,
        )
        # Nhánh chapter dùng chapter_title/self.title, không đụng tới cleanup này.
        self.assertIn("Chapter_Three", article.safe_stem)


if __name__ == "__main__":
    unittest.main()
