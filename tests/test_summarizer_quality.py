import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ebook_translator.core import summarizer  # noqa: E402
from ebook_translator.core.cache import TranslationCache  # noqa: E402
from ebook_translator.models import Book, Chapter  # noqa: E402


class FakeLLM:
    model = "fake-model"
    total_tokens = 0

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def complete(self, **kwargs):
        self.calls.append(kwargs)
        return self.replies.pop(0)


def _lesson(body: str, insights=("Ý một", "Ý hai", "Ý ba"), words: int = 0) -> dict:
    filler = " ".join(["chữ"] * words)
    return {
        "title": "Bài học",
        "intro": f"<p>{body}</p>",
        "sections": [
            {"heading": "Mục 1", "reasoning": "Vì A nên B.", "html": f"<p>{body} {filler}</p>", "commentary": ""},
            {"heading": "Mục 2", "reasoning": "Vì C nên D.", "html": "<p>Nội dung.</p>", "commentary": ""},
        ],
        "key_insights": list(insights),
        "assumptions_limits": "",
        "exercises": ["Hỏi 1?", "Hỏi 2?"],
        "action": "<p>Làm ngay.</p>",
    }


def test_lesson_length_scales_with_source():
    small = summarizer.lesson_word_range(1500)
    large = summarizer.lesson_word_range(20_000)
    assert small[1] == summarizer.LESSON_WORDS_FLOOR
    assert large[1] == summarizer.LESSON_WORDS_CEIL
    assert small[1] < large[1]
    assert summarizer.lesson_word_range(5000) == (1500, 2000)


def test_validate_uses_lesson_specific_range():
    short = _lesson("Nội dung", words=700)
    assert not any("total length" in e for e in summarizer._validate_lesson(short, 675, 900))
    assert any("total length" in e for e in summarizer._validate_lesson(short, 2400, 4000))


def test_unsupported_numbers_and_names_are_detected():
    source = "In 2019, Daniel Kahneman surveyed 1,200 managers. Three of them quit."
    lesson = _lesson("Năm 2019, Daniel Kahneman khảo sát 1.200 quản lý; 47% nghỉ việc theo Harvard Business.")
    missing = summarizer.find_unsupported_claims(lesson, source, lesson_index=2)
    assert "47" in missing
    assert "Harvard Business" in missing
    assert "2019" not in missing and "1.200" not in missing
    assert "Daniel Kahneman" not in missing


def test_commentary_is_exempt_from_grounding():
    lesson = _lesson("Nội dung không số liệu.")
    lesson["sections"][0]["commentary"] = "<p>Theo Robert Cialdini, 80% người...</p>"
    assert summarizer.find_unsupported_claims(lesson, "no numbers here") == []


def test_ground_lesson_fixes_once_and_skips_when_clean():
    source = "The study followed 300 people."
    clean = summarizer._sanitize_lesson(_lesson("Nghiên cứu theo dõi 300 người.", words=700))
    llm = FakeLLM([])
    assert summarizer._ground_lesson(llm, "sys", "prompt", clean, source, 1, 675, 900) is clean
    assert llm.calls == []  # không tốn lệnh gọi khi bài đã bám nguồn

    dirty = summarizer._sanitize_lesson(_lesson("Nghiên cứu theo dõi 450 người.", words=700))
    fixed = _lesson("Nghiên cứu theo dõi 300 người.", words=700)
    llm = FakeLLM([json.dumps(fixed, ensure_ascii=False)])
    out = summarizer._ground_lesson(llm, "sys", "prompt", dirty, source, 1, 675, 900)
    assert len(llm.calls) == 1
    assert "450" in llm.calls[0]["messages"][0]["content"]
    assert "300" in out["intro"]


def test_lesson_prompt_contains_book_map_and_previous_insights():
    chapters = [Chapter(id=f"c{i}", title=f"Chapter {i}", html="<p>x</p>", order=i) for i in range(1, 4)]
    by_id = {c.id: c for c in chapters}
    plans = [summarizer.LessonPlan(index=i, chapter_ids=[f"c{i}"], source_title=f"Chương {i}", source_words=3000) for i in range(1, 4)]
    book_map = summarizer._book_map(plans, by_id)
    prev = summarizer._prev_lesson_context(1, {"title": "Bài đầu", "key_insights": ["Điểm A", "Điểm B"]})
    prompt = summarizer._lesson_prompt(plans[1], 3, "SOURCE", prev, book_map, by_id)
    assert '- Bài 3: "Chapter 3"' in prompt
    assert "Điểm B" in prompt
    assert "900-1200" in prompt


def test_notes_carry_previous_tail(tmp_path, monkeypatch):
    # Nguồn đủ dài để đi nhánh map-reduce, cắt thành ≥2 chunk.
    para = "<p>" + " ".join(["word"] * 400) + "</p>"
    chap = Chapter(id="c1", title="Long", html=para * 30, order=1)
    plan = summarizer.LessonPlan(index=1, chapter_ids=["c1"], source_title="Chương 1", source_words=12_000)
    monkeypatch.setattr(summarizer, "split_html", lambda html, max_tokens: [html[: len(html) // 2], html[len(html) // 2:]])
    llm = FakeLLM(["- note một\n- note hai", "- note ba"])
    summarizer._build_source(plan, {"c1": chap}, llm, TranslationCache(tmp_path), "v")
    second_prompt = llm.calls[1]["messages"][0]["content"]
    assert "note hai" in second_prompt
    assert "note hai" not in llm.calls[0]["messages"][0]["content"]


def test_brief_json_written(tmp_path):
    lessons_json = [_lesson("Nội dung", words=700)]
    overview = json.dumps({"intro_html": "<p>Giới thiệu</p>", "one_page_summary_html": "<p>Đoạn 1</p><p>Đoạn 2</p>"})
    llm = FakeLLM([json.dumps(lessons_json[0], ensure_ascii=False), overview])
    book = Book(
        title="T", author="A", language="en",
        chapters=[Chapter(id="c1", title="One", html="<p>" + "word " * 300 + "</p>", order=1)],
    )
    analysis = summarizer.BookAnalysis(book_context="ctx", themes=["x"], chapter_roles={"c1": "content"})
    plans = [summarizer.LessonPlan(index=1, chapter_ids=["c1"], source_title="Chương 1", source_words=300)]
    brief_path = tmp_path / "b.brief.json"
    summarizer.summarize_book(book, llm, analysis, plans, TranslationCache(tmp_path), brief_path=brief_path)
    brief = json.loads(brief_path.read_text(encoding="utf-8"))
    assert brief["one_page_summary"] == ["Đoạn 1", "Đoạn 2"]
    assert brief["lessons"][0]["title"] == "Bài học"
