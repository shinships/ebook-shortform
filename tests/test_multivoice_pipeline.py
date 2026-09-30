"""Podcast YouTube đa giọng: phụ đề có mốc thời gian, dịch hội thoại, dàn giọng, dựng tập."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import generate_podcast as gp  # noqa: E402
from ebook_translator.core import article as art  # noqa: E402
from ebook_translator.core.speakers import Speaker, SpeakerPlan  # noqa: E402
from ebook_translator.core.tts import assign_overflow_voices  # noqa: E402
from ebook_translator.core.youtube import _cues_to_text, _parse_cues  # noqa: E402

AUTO_VTT = """WEBVTT
Kind: captions
Language: en

00:00:00.160 --> 00:00:02.869 align:start position:0%

hey<00:00:00.480><c> everyone</c><00:00:00.880><c> welcome</c>

00:00:02.869 --> 00:00:02.879 align:start position:0%
hey everyone welcome


00:00:02.879 --> 00:00:05.269 align:start position:0%
hey everyone welcome
to<00:00:03.120><c> the</c><00:00:03.400><c> [Music]</c><00:00:03.900><c> show</c>
"""

MANUAL_VTT = """WEBVTT

00:00:01.000 --> 00:00:03.000
&gt;&gt; Welcome back.

00:00:03.000 --> 00:00:05.000
&gt;&gt; Thanks for having me.
"""


def test_auto_caption_word_timings():
    cues = _parse_cues(AUTO_VTT, is_vtt=True)
    assert [c.text for c in cues] == ["hey everyone welcome", "to the show"]
    assert cues[0].word_starts == [0.16, 0.48, 0.88]
    # "[Music]" bị bỏ nên mốc từng từ vẫn khớp số từ
    assert cues[1].word_starts == [2.879, 3.12, 3.9]
    assert _cues_to_text(cues) == "hey everyone welcome to the show"


def test_manual_caption_markers_kept():
    cues = _parse_cues(MANUAL_VTT, is_vtt=True)
    assert [c.turn_start for c in cues] == [True, True]
    assert (cues[1].start, cues[1].end) == (3.0, 5.0)
    assert _cues_to_text(cues) == "\n>> Welcome back. \n>> Thanks for having me."


def test_skipped_range_punctuates_previous_cue():
    cues = _parse_cues(MANUAL_VTT.replace("Welcome back.", "Welcome back"), skip_ranges=[(3.0, 5.0)], is_vtt=True)
    assert [c.text for c in cues] == ["Welcome back"]
    vtt = MANUAL_VTT.replace("Welcome back.", "Welcome back") + "\n00:00:06.000 --> 00:00:07.000\nNext line.\n"
    cues = _parse_cues(vtt, skip_ranges=[(3.0, 5.0)], is_vtt=True)
    assert [c.text for c in cues] == ["Welcome back.", "Next line."]


class _FakeLLM:
    model = "fake"

    def __init__(self, reply_fn):
        self.reply_fn = reply_fn
        self.calls = []

    def complete(self, **kwargs):
        self.calls.append(kwargs)
        return self.reply_fn(kwargs)


def _echo_tags(kwargs):
    """Trả lại đúng các dấu @@Tn:Sx@@ kèm 'dịch' để translate_turns tách được."""
    import re

    content = kwargs["messages"][0]["content"]
    part = content.split("sang tiếng Việt:\n\n", 1)[-1]
    tags = re.findall(r"@@T\d+:S\d+@@", part)
    return "\n".join(f"{t} bản dịch {t[3:-2]}" for t in tags) or "một lượt"


def test_translate_turns_sends_cast_names_and_context():
    turns = [
        ("S1", "Welcome, Catherine Lee. " + "x" * 60),
        ("S2", "Thanks, Mark. Catherine Lee here. " + "y" * 60),
        ("S1", "Tell me about Stanford. " + "z" * 60),
        ("S2", "Stanford was great. " + "w" * 60),
    ]
    speakers = [Speaker("S1", "Mark", "male", "host"), Speaker("S2", "Catherine Lee", "female", "guest")]
    llm = _FakeLLM(_echo_tags)
    out = art.translate_turns(turns, llm=llm, title="Talk", max_chunk_chars=200, speakers=speakers)
    assert [sid for sid, _ in out] == ["S1", "S2", "S1", "S2"]
    first = llm.calls[0]
    assert "(English term)" not in first["system"] and "ngoặc" in first["system"]
    prompt = first["messages"][0]["content"]
    assert "S2: Catherine Lee (nữ, khách)" in prompt and 'S2 → "chị"' in prompt
    assert "Catherine Lee" in prompt.split("TÊN RIÊNG", 1)[1]
    assert "@@T0:S1@@" in prompt
    # Cụm thứ hai nhận ngữ cảnh từ cụm trước
    assert "NGỮ CẢNH" in llm.calls[1]["messages"][0]["content"]


def test_tag_regex_accepts_old_and_new_format():
    assert art._split_tagged("@@T0@@ a @@T1:S2@@ b", [0, 1]) == {0: "a", 1: "b"}


def test_proper_nouns_skip_sentence_initial_words():
    names = art.extract_proper_nouns(["So Catherine said. Then Catherine left. Andrew Huberman agreed."])
    assert names[:2] == ["Catherine", "Andrew Huberman"]
    assert "So" not in names and "Then" not in names


def test_overflow_voices_avoid_adjacent_clash():
    # 3 vai nữ, ZeroTTS chỉ còn 2 giọng nữ sau khi trừ giọng dẫn → một vai phải dùng lại.
    turns = [("A", "x" * 500), ("B", "y" * 300), ("A", "x" * 500), ("C", "z" * 50), ("B", "y" * 300)]
    voice_map = {"A": "baotrang", "B": "kimoanh", "C": "kimoanh"}
    out = assign_overflow_voices(turns, voice_map, engine="zerotts", reserved={"maichi"})
    assert out["A"] == "baotrang" and out["B"] == "kimoanh"
    # C nói kề cả A và B → chọn giọng nữ còn trống, không trùng hàng xóm
    assert out["C"] not in (out["A"], out["B"], "maichi")


def test_gender_roster_orders_by_talk_share():
    plan = SpeakerPlan(
        speakers=[Speaker("S1", gender="male"), Speaker("S2", gender="female")],
        talk_share={"S1": 0.2, "S2": 0.8},
    )
    assert list(plan.gender_roster()) == ["S2", "S1"]


def test_cast_intro_line_dedupes_and_limits():
    speakers = [Speaker(f"S{i}", name) for i, name in enumerate(
        ["Mark Zuckerberg", "Mark Zuckerberg", "Khách mời", "Lindsay Jones", "S5", "Người dẫn", "Agrippa"], 1)]
    share = {sp.id: 1 / (i + 1) for i, sp in enumerate(speakers)}
    line = gp.cast_intro_line(SpeakerPlan(speakers=speakers, talk_share=share))
    assert line.count("Mark Zuckerberg") == 1
    assert "Khách mời" not in line and "S5" not in line
    assert "cùng 4 người khác" in line
    two = SpeakerPlan(speakers=[Speaker("S1", "An"), Speaker("S2", "Bình")])
    assert gp.cast_intro_line(two) == " Nội dung là cuộc trò chuyện giữa An và Bình."


def test_critique_length_is_proportional():
    assert gp.critique_target_chars(2000) == 800
    assert gp.critique_target_chars(8000) == 2000
    assert gp.critique_target_chars(100000) == 3500


def test_natural_turn_gap():
    host, s1, s2 = ("HOST", "x" * 300), ("S1", "ngắn"), ("S2", "cũng ngắn")
    assert gp.natural_turn_gap(host, s1) == 1.0
    assert gp.natural_turn_gap(s1, s2) == 0.35
    assert gp.natural_turn_gap(("S1", "x" * 400), s2) == 0.6


def test_full_podcast_chapters_use_youtube_marks():
    starts = [("HOST", 0.0), ("S1", 20.0), ("S2", 60.0), ("S1", 300.0), ("HOST", 900.0)]
    marks = {1: "Mở đầu", 3: "Giấc ngủ"}
    assert gp.full_podcast_chapters(starts, marks) == [
        (0.0, "Giới thiệu"), (20.0, "Mở đầu"), (300.0, "Giấc ngủ"), (900.0, "Góc nhìn phản biện & mở rộng"),
    ]


def test_body_chapter_marks_follow_split_episodes():
    body = [("S1", "a" * 10), ("S2", "b" * 10), ("S1", "c" * 10)]
    chapters = [{"start_time": 0, "title": "Intro"}, {"start_time": 100, "title": "Sleep"}]
    marks = gp._body_chapter_marks(body, [0.0, 50.0, 101.0], chapters, llm=None)
    assert marks == {0: "Intro", 2: "Sleep"}
    # Lượt giữa bị split_into_episodes cắt làm hai mảnh ở hai tập
    episodes = [[("S1", "a" * 10), ("S2", "b" * 4)], [("S2", "b" * 6), ("S1", "c" * 10)]]
    assert gp._locate_body_turns(body, episodes) == [(0, 0), (0, 1), (1, 1)]
