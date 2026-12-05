"""Regression: bài viết gốc tiếng Việt không được lấy câu nhận xét của LLM
("Văn bản bạn cung cấp vốn đã được viết bằng Tiếng Việt.") làm tiêu đề podcast.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ebook_translator.core.article import (
    ARTICLE_TRANSLATE_SYSTEM_PROMPT,
    ArticleContent,
    _is_meta_reply,
    _pick_title,
    is_vietnamese_text,
    translate_article,
)

META = "Văn bản bạn cung cấp vốn đã được viết bằng Tiếng Việt."

VI_TEXT = (
    "Trí tuệ nhân tạo đang thay đổi cách chúng ta làm việc mỗi ngày. "
    "Nhiều doanh nghiệp Việt Nam đã bắt đầu ứng dụng các mô hình ngôn ngữ lớn "
    "để tự động hoá việc chăm sóc khách hàng và phân tích dữ liệu.\n\n"
    "Tuy nhiên, chuyên gia cảnh báo rằng việc triển khai cần có lộ trình rõ ràng."
)
EN_TEXT = (
    "Artificial intelligence is changing how we work every day. "
    "Many companies have started using large language models to automate "
    "customer support and data analysis.\n\nExperts warn that rollouts need a clear roadmap."
)


class FakeLLM:
    model = "fake"

    def __init__(self, translate_reply: str = "") -> None:
        self.translate_reply = translate_reply
        self.systems: list[str] = []

    def complete(self, system: str, messages, max_tokens: int = 0, temperature: float | None = None) -> str:
        self.systems.append(system)
        if system == ARTICLE_TRANSLATE_SYSTEM_PROMPT:
            return self.translate_reply
        if system.startswith("Dịch tiêu đề"):
            return META
        return "Tóm tắt: Nội dung chính.\nÝ chính:\n- Ý một\nTags: #ai"


def make_article(title: str, text: str) -> ArticleContent:
    return ArticleContent(
        url="https://example.com/a",
        title=title,
        author="Tác giả",
        domain="example.com",
        publish_date="",
        text=text,
        html="",
        word_count=len(text.split()),
    )


class VietnameseDetectionTests(unittest.TestCase):
    def test_detects_vietnamese(self) -> None:
        self.assertTrue(is_vietnamese_text(VI_TEXT))

    def test_rejects_english_and_empty(self) -> None:
        self.assertFalse(is_vietnamese_text(EN_TEXT))
        self.assertFalse(is_vietnamese_text(""))

    def test_meta_reply(self) -> None:
        self.assertTrue(_is_meta_reply(META))
        self.assertTrue(_is_meta_reply("**Dưới đây là bản dịch:**"))
        self.assertFalse(_is_meta_reply("Trí tuệ nhân tạo thay đổi công việc"))
        self.assertEqual(_pick_title(META, "Gốc"), "Gốc")
        self.assertEqual(_pick_title("## Tiêu đề hay", "Gốc"), "Tiêu đề hay")


class TranslateArticleTitleTests(unittest.TestCase):
    def test_vietnamese_source_skips_translation(self) -> None:
        llm = FakeLLM(translate_reply=META)
        article = make_article("AI thay đổi cách làm việc", VI_TEXT)
        out = translate_article(article, llm=llm, save_output=False)
        self.assertEqual(out.title_vi, "AI thay đổi cách làm việc")
        self.assertEqual(out.content_vi, VI_TEXT)
        self.assertTrue(out.source_is_vi)
        self.assertNotIn(ARTICLE_TRANSLATE_SYSTEM_PROMPT, llm.systems)

    def test_vietnamese_long_source_skips_translation(self) -> None:
        llm = FakeLLM(translate_reply=META)
        long_text = "\n\n".join([VI_TEXT] * 60)
        article = make_article("Bài dài tiếng Việt", long_text)
        out = translate_article(article, llm=llm, save_output=False)
        self.assertEqual(out.title_vi, "Bài dài tiếng Việt")
        self.assertNotIn(ARTICLE_TRANSLATE_SYSTEM_PROMPT, llm.systems)

    def test_meta_first_line_not_used_as_title(self) -> None:
        llm = FakeLLM(translate_reply=f"{META}\n\nTrí tuệ nhân tạo đang thay đổi công việc.")
        article = make_article("AI is changing work", EN_TEXT)
        out = translate_article(article, llm=llm, save_output=False)
        self.assertFalse(out.source_is_vi)
        self.assertEqual(out.title_vi, "AI is changing work")
        self.assertNotIn(META, out.content_vi)

    def test_english_translation_title_kept(self) -> None:
        llm = FakeLLM(translate_reply="# AI đang thay đổi công việc\n\nNội dung dịch.")
        article = make_article("AI is changing work", EN_TEXT)
        out = translate_article(article, llm=llm, save_output=False)
        self.assertEqual(out.title_vi, "AI đang thay đổi công việc")
        self.assertEqual(out.content_vi, "Nội dung dịch.")


if __name__ == "__main__":
    unittest.main()
