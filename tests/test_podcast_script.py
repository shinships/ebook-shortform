import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import generate_podcast as gp  # noqa: E402


class FakeLLM:
    model = "fake"

    def __init__(self, replies=None, reply_fn=None):
        self.replies = list(replies or [])
        self.reply_fn = reply_fn
        self.calls = []

    def complete(self, **kwargs):
        self.calls.append(kwargs)
        if self.reply_fn:
            return self.reply_fn(kwargs)
        return self.replies.pop(0)


def test_style_issues_flag_banned_and_filler_overuse():
    script = "Hôm nay ta bẻ khóa cuốn sách. " + "Điều này thực sự quan trọng. " * 5
    issues = gp.script_style_issues(script)
    assert any("bẻ khóa" in i for i in issues)
    assert any("thực sự" in i for i in issues)
    assert gp.script_style_issues("Một kịch bản bình thường, rõ ràng.") == []


def test_revise_only_when_needed():
    good = "a" * 3000
    llm = FakeLLM()
    assert gp.revise_script_if_needed(good, llm, "sys", 2500, 3500, 4500) is good
    assert llm.calls == []

    short = "Mở đầu gai góc. " + "b" * 1000
    llm = FakeLLM(["c" * 3000])
    out = gp.revise_script_if_needed(short, llm, "sys", 2500, 3500, 4500)
    assert out == "c" * 3000
    msg = llm.calls[0]["messages"][0]["content"]
    assert "gai góc" in msg and "quá ngắn" in msg


def test_revise_keeps_original_when_revision_is_broken():
    script = "Mở đầu gai góc. " + "b" * 3000
    llm = FakeLLM(["cụt"])
    assert gp.revise_script_if_needed(script, llm, "sys", 2500, 3500, 4500) == script


def test_condense_source_covers_whole_text():
    parts = [f"Phần {i}: " + ("nội dung " * 400) for i in range(12)]
    text = "\n\n".join(parts)  # ~45k ký tự
    seen = []

    def reply(kwargs):
        content = kwargs["messages"][0]["content"]
        seen.append(content)
        return "- ghi chú ngắn"

    out = gp.condense_source(text, FakeLLM(reply_fn=reply), max_chars=20_000, title="Sách")
    assert len(out) <= 20_000
    joined = "\n".join(seen)
    # Phần giữa và phần cuối đều được đọc (bản cũ bỏ phần giữa)
    assert "Phần 6:" in joined and "Phần 11:" in joined


def test_condense_source_noop_when_short():
    llm = FakeLLM()
    assert gp.condense_source("ngắn", llm, 1000, "x") == "ngắn"
    assert llm.calls == []


def test_full_podcast_chapters():
    starts = [("HOST", 0.0), ("S1", 20.0), ("S2", 60.0), ("S1", 90.0), ("HOST", 1200.0), ("HOST", 1210.0)]
    assert gp.full_podcast_chapters(starts) == [
        (0.0, "Giới thiệu"),
        (20.0, "Nội dung gốc"),
        (1200.0, "Góc nhìn phản biện & mở rộng"),
    ]
    assert gp.full_podcast_chapters([]) == []


def test_intro_pick_is_stable_but_varies():
    options = ("a", "b", "c")
    assert gp._pick("Sách X|1", options) == gp._pick("Sách X|1", options)
    picks = {gp._pick(f"Sách {i}|1", options) for i in range(20)}
    assert len(picks) > 1


def test_generate_script_uses_condensed_source(monkeypatch):
    long_text = "\n\n".join(f"Đoạn {i} " + "chữ " * 1000 for i in range(30))  # ~150k ký tự
    calls = []

    class _LLM(FakeLLM):
        def __init__(self, *a, **k):
            super().__init__(reply_fn=self._reply)

        def _reply(self, kwargs):
            calls.append(kwargs)
            if "ghi chú" in kwargs["system"]:
                return "- ý chính của phần"
            return "Xin chào, tôi là Mai Chi. " + "nội dung podcast " * 450

    monkeypatch.setattr(gp, "LLMClient", _LLM)
    script = gp.generate_podcast_script(long_text, "Sách dài", voice_code="maichi", mode="deep", engine="zerotts")
    final_prompt = calls[-1]["messages"][0]["content"]
    assert "ý chính của phần" in final_prompt
    assert "[... các chương tiếp theo ...]" not in final_prompt
    assert calls[-1]["temperature"] == gp.PODCAST_SCRIPT_TEMPERATURE
    assert script.startswith("Xin chào")
