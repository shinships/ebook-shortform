import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ebook_translator.core import summarizer  # noqa: E402
from ebook_translator.core.cache import TranslationCache  # noqa: E402
from ebook_translator.core.llm import LLMTruncatedError  # noqa: E402
from ebook_translator.models import Book, Chapter  # noqa: E402


class FakeLLM:
    model = "fake-model"

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def complete(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def _book():
    return Book(
        title="Test Book",
        author="Someone",
        language="en",
        chapters=[Chapter(id="c1", title="One", html="<p>" + "word " * 50 + "</p>", order=1)],
    )


def _lessons():
    return [{"title": "Bài một", "key_insights": ["Ý một", "Ý hai"]}]


def test_overview_retries_and_does_not_cache_empty(tmp_path):
    cache = TranslationCache(tmp_path)
    analysis = summarizer.BookAnalysis(book_context="ctx", themes=["a"])

    llm = FakeLLM(["not json", '{"intro_html": ""}'])
    html = summarizer._generate_overview(llm, _book(), analysis, _lessons(), cache, "v")
    assert len(llm.calls) == 2
    assert all(c["json_mode"] for c in llm.calls)
    assert not list(cache.dir.iterdir()), "kết quả rỗng không được ghi cache"
    assert "<h1>Về cuốn sách này</h1>" in html

    good = json.dumps({"intro_html": "<p>Giới thiệu</p>", "one_page_summary_html": "<p>Tóm</p>"})
    llm2 = FakeLLM([good])
    html2 = summarizer._generate_overview(llm2, _book(), analysis, _lessons(), cache, "v")
    assert "Giới thiệu" in html2
    assert len(list(cache.dir.iterdir())) == 1


def test_legacy_empty_cache_entry_is_treated_as_miss(tmp_path):
    cache = TranslationCache(tmp_path)
    prompt_llm = FakeLLM([json.dumps({"synthesis_html": "<p>S</p>", "final_action_html": "<p>A</p>"})])

    # Mô phỏng cache "{}" do phiên bản cũ ghi lại khi parse lỗi.
    lessons = _lessons()
    prompt = summarizer.RECAP_PROMPT.format(
        title="Test Book",
        author="Someone",
        insights_block="Bài 1 — Bài một:\n- Ý một\n- Ý hai",
    )
    key = TranslationCache.key(f"recap:{prompt}", "fake-model", "v")
    cache.put(key, "{}")

    html = summarizer._generate_recap(prompt_llm, _book(), lessons, cache, "v")
    assert len(prompt_llm.calls) == 1
    assert "<p>S</p>" in html


def test_analysis_retries_on_truncation_and_marks_empty():
    llm = FakeLLM([LLMTruncatedError("cut"), "{}"])
    analysis = summarizer.analyze_book(_book(), llm)
    assert len(llm.calls) == 2
    assert analysis.is_empty

    good = json.dumps({"book_context": "Sách về X", "themes": ["X"], "chapter_roles": {"c1": "content"}})
    analysis2 = summarizer.analyze_book(_book(), FakeLLM([good]))
    assert not analysis2.is_empty
    assert analysis2.book_context == "Sách về X"
