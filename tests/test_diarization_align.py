"""Phân vai theo giọng thật: ghép transcript có mốc thời gian với kết quả diarization."""

import re
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ebook_translator.core.diarization import (  # noqa: E402
    DiarizationResult,
    DiarSegment,
    estimate_f0,
    gender_from_f0,
    pitch_track,
)
from ebook_translator.core.speakers import (  # noqa: E402
    Cue,
    detect_speakers,
    drop_backchannels,
    is_backchannel,
    turns_from_diarization,
)


def _cues(*lines):
    """lines: (start, end, text[, turn_start])"""
    return [Cue(start=a, end=b, text=t, turn_start=bool(rest and rest[0])) for a, b, t, *rest in lines]


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s)


def test_two_speakers_follow_the_audio():
    cues = _cues(
        (0.0, 4.0, "Welcome back to the show. Today we talk sleep."),
        (4.0, 8.0, "Thanks for having me. Sleep is my favorite topic."),
        (8.0, 12.0, "So where should people start?"),
    )
    segs = [DiarSegment(0.0, 4.0, 0), DiarSegment(4.0, 8.0, 1), DiarSegment(8.0, 12.0, 0)]
    out = turns_from_diarization(cues, segs)
    assert [sid for sid, _ in out.turns] == ["S1", "S2", "S1"]
    assert out.turns[1][1].startswith("Thanks for having me")
    assert out.turn_times == [0.0, 4.0, 8.0]
    assert abs(sum(out.talk_share.values()) - 1.0) < 1e-6
    # Không mất chữ
    assert _norm(" ".join(t for _, t in out.turns)) == _norm(" ".join(c.text for c in cues))


def test_turn_markers_are_hard_boundaries():
    # Diarization lệch sang lượt sau 1 giây, nhưng marker ">>" chỉ đúng chỗ đổi người.
    cues = _cues(
        (0.0, 5.0, "I think the key is consistency every single day."),
        (5.0, 9.0, "Right, and how do you stay consistent when traveling?", True),
    )
    segs = [DiarSegment(0.0, 6.0, 0), DiarSegment(6.0, 9.0, 1)]
    out = turns_from_diarization(cues, segs)
    assert [sid for sid, _ in out.turns] == ["S1", "S2"]
    assert out.turns[1][1].startswith("Right, and how")


def test_short_mid_sentence_flip_is_smoothed_but_short_sentence_kept():
    cues = _cues(
        (0.0, 6.0, "The main thing about light exposure in the morning is that it sets"),
        (6.0, 10.0, "your circadian clock for the whole day."),
        (10.0, 11.0, "Hi Mark."),
        (11.0, 16.0, "Anyway the second thing I wanted to mention is temperature."),
    )
    segs = [
        DiarSegment(0.0, 6.2, 0),
        DiarSegment(6.2, 6.8, 1),     # nhiễu 0,6 s giữa câu
        DiarSegment(6.8, 10.0, 0),
        DiarSegment(10.0, 11.0, 1),   # câu ngắn trọn vẹn → lượt thật
        DiarSegment(11.0, 16.0, 0),
    ]
    out = turns_from_diarization(cues, segs)
    assert [t for _, t in out.turns] == [
        "The main thing about light exposure in the morning is that it sets your circadian clock for the whole day.",
        "Hi Mark.",
        "Anyway the second thing I wanted to mention is temperature.",
    ]


def test_tiny_cluster_is_absorbed():
    cues = _cues(
        (0.0, 30.0, "A long monologue sentence number one. " * 3),
        (30.0, 31.5, "Laughs loudly here."),
        (31.5, 60.0, "More monologue continues for a while. " * 3),
        (60.0, 90.0, "Second person finally answers at length. " * 3),
    )
    segs = [
        DiarSegment(0.0, 30.0, 0), DiarSegment(30.0, 31.5, 2),
        DiarSegment(31.5, 60.0, 0), DiarSegment(60.0, 90.0, 1),
    ]
    out = turns_from_diarization(cues, segs)
    assert [sid for sid, _ in out.turns] == ["S1", "S2"]


def test_mixed_gender_cluster_is_split_by_pitch():
    cues = _cues(
        (0.0, 5.0, "I have been getting your website ready."),
        (5.0, 10.0, "Okay that sounds perfect to me."),
        (10.0, 15.0, "The latest numbers came in on Teams today."),
        (15.0, 20.0, "Great, send them over to the board please."),
    )
    # Embedding gộp nhầm cả bốn câu vào một cụm; cao độ cho thấy nam/nữ xen kẽ.
    segs = [DiarSegment(0.0, 20.0, 0)]

    def f0_between(a, b):
        return 120.0 if int(a // 5) % 2 == 0 else 210.0

    out = turns_from_diarization(cues, segs, f0_between)
    assert [sid for sid, _ in out.turns] == ["S1", "S2", "S1", "S2"]
    assert out.genders == {"S1": "male", "S2": "female"}


def test_backchannels_between_same_speaker_are_dropped():
    assert is_backchannel("Yeah.")
    assert is_backchannel("Mm-hmm, right.")
    assert not is_backchannel("Yeah, that is exactly my point about sleep.")
    turns = [("S1", "Part one of a story"), ("S2", "Yeah."), ("S1", "and part two."), ("S2", "Right.")]
    out, times, dropped = drop_backchannels(turns, [0.0, 5.0, 6.0, 9.0])
    assert dropped == 1
    assert out == [("S1", "Part one of a story and part two."), ("S2", "Right.")]
    assert times == [0.0, 9.0]


def test_detect_speakers_prefers_audio_branch():
    cues = _cues(
        (0.0, 4.0, "Welcome back to the show everyone."),
        (4.0, 8.0, "Thanks for having me here today."),
        (8.0, 12.0, "Let us start with your new book."),
    )
    text = " ".join(c.text for c in cues)
    diar = DiarizationResult(
        segments=[DiarSegment(0.0, 4.0, 0), DiarSegment(4.0, 8.0, 1), DiarSegment(8.0, 12.0, 0)],
        pitch_start=0.0,
        pitch_track=[120.0] * 20 + [215.0] * 20 + [120.0] * 20,
    )
    plan = detect_speakers(text, use_llm=False, cues=cues, diarization=diar)
    assert plan.source == "audio"
    assert [sid for sid, _ in plan.turns] == ["S1", "S2", "S1"]
    assert plan.turn_times == [0.0, 4.0, 8.0]
    assert {sp.id: sp.gender for sp in plan.speakers} == {"S1": "male", "S2": "female"}
    assert plan.voice_measured == {"S1", "S2"}


def test_detect_speakers_trusts_markers_when_audio_hears_one_voice():
    text = ">> Hello there. >> Hi, thanks. >> So tell me more. >> Sure thing."
    cues = [Cue(0.0, 8.0, text.replace(">> ", ""))]
    diar = DiarizationResult(segments=[DiarSegment(0.0, 8.0, 0)])
    plan = detect_speakers(text, use_llm=False, use_llm_segmentation=False, cues=cues, diarization=diar)
    assert plan.source == "markers"
    assert plan.is_multi


def test_pitch_estimation_and_track():
    sr = 16000
    t = np.arange(sr * 2) / sr
    for f, gender in ((110, "male"), (220, "female")):
        x = (np.sin(2 * np.pi * f * t) + 0.5 * np.sin(4 * np.pi * f * t)).astype(np.float32)
        f0 = estimate_f0(x)
        assert abs(f0 - f) < 3
        assert gender_from_f0(f0) == gender
    assert gender_from_f0(165.0) == "unknown"
    assert gender_from_f0(None) == "unknown"

    silence = np.zeros(sr, dtype=np.float32)
    tone = (np.sin(2 * np.pi * 110 * np.arange(sr) / sr)).astype(np.float32)
    track = pitch_track(np.concatenate([silence, tone]))
    diar = DiarizationResult(pitch_track=track)
    assert diar.f0_between(0.0, 0.8) is None
    assert abs(diar.f0_between(1.2, 1.9) - 110) < 3


def test_diarization_result_json_roundtrip():
    res = DiarizationResult(
        segments=[DiarSegment(1.0, 2.0, 3)], genders={3: "female"}, pitch_hz={3: 210.0},
        elapsed_sec=1.5, pitch_start=10.0, pitch_track=[0.0, 200.0],
    )
    back = DiarizationResult.from_json(res.to_json())
    assert back == res
