import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ebook_translator.core import tts  # noqa: E402

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _make_quiet_speechlike_wav(path: Path, seconds: int = 20) -> None:
    # Tone điều biên, mức thấp (~-30 LUFS) — giống bản TTS chưa chuẩn hoá.
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-f", "lavfi",
         "-i", f"sine=frequency=220:sample_rate=48000:duration={seconds}",
         "-af", "volume=0.03,tremolo=f=3:d=0.7", str(path)],
        check=True, capture_output=True,
    )


@needs_ffmpeg
def test_encode_final_mp3_hits_podcast_loudness(tmp_path, monkeypatch):
    monkeypatch.delenv("PODCAST_BITRATE", raising=False)
    src = tmp_path / "in.wav"
    out = tmp_path / "out.mp3"
    _make_quiet_speechlike_wav(src)

    assert tts.encode_final_mp3(src, out, speed=1.15)

    m = tts.measure_loudness(out)
    assert m is not None
    assert abs(float(m["input_i"]) - tts.LOUDNORM_TARGET_I) <= 1.0
    assert float(m["input_tp"]) <= -1.0

    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=channels,bit_rate,sample_rate",
         "-of", "csv=p=0", str(out)],
        capture_output=True, text=True, check=True,
    ).stdout
    assert probe.startswith("48000,1,")  # mono 48kHz


@needs_ffmpeg
def test_encode_final_mp3_reports_ffmpeg_failure(tmp_path):
    missing = tmp_path / "missing.wav"
    out = tmp_path / "out.mp3"
    assert tts.encode_final_mp3(missing, out) is False
    assert not out.exists()
    assert not out.with_suffix(".wav").exists()


@needs_ffmpeg
def test_audio_qa_flags_duration_mismatch(tmp_path):
    src = tmp_path / "in.wav"
    out = tmp_path / "out.mp3"
    _make_quiet_speechlike_wav(src, seconds=10)
    assert tts.encode_final_mp3(src, out, speed=1.0)

    # Kịch bản ~20 phút mà file chỉ 10 giây → phải bị đánh dấu.
    report = tts.audio_qa(out, script_text="a" * 20_000, engine="zerotts", speed=1.0)
    assert report["ok"] is False
    assert report["problems"]
    assert "LUFS" in tts.format_audio_qa(report)


def test_podcast_bitrate_env(monkeypatch):
    monkeypatch.delenv("PODCAST_BITRATE", raising=False)
    assert tts.podcast_bitrate() == "96k"
    monkeypatch.setenv("PODCAST_BITRATE", "128k")
    assert tts.podcast_bitrate_kbps() == 128
    monkeypatch.setenv("PODCAST_BITRATE", "junk")
    assert tts.podcast_bitrate_kbps() == tts.DEFAULT_BITRATE_KBPS


def test_strip_caption_tags_keeps_other_brackets():
    text = "Họ sẽ hốt [tiếng nhạc] bạc. [Music] Xong [Applause]. Xem [Phụ lục A] nhé."
    cleaned = tts.strip_caption_tags(text)
    assert "tiếng nhạc" not in cleaned
    assert "Music" not in cleaned
    assert "Applause" not in cleaned
    assert "[Phụ lục A]" in cleaned
    assert "hốt bạc." in cleaned


def test_segment_for_engine_normalizes_zerotts_text():
    pytest.importorskip("zerotts")
    segments = tts._segment_for_engine("Ngày 12/3/2024, lãi tăng 15%.", "zerotts")
    joined = " ".join(segments)
    assert "12/3/2024" not in joined
    assert "phần trăm" in joined


class _FakeVieneu:
    """Giả VieNeu: mỗi giọng một mức âm lượng, có thể lỗi theo yêu cầu."""

    def __init__(self, fail_on: str | None = None):
        self.fail_on = fail_on

    def infer(self, text, voice=None):
        import numpy as np

        if self.fail_on and self.fail_on in text:
            raise RuntimeError("boom")
        amp = 0.4 if voice == "loud" else 0.05
        t = np.arange(int(0.5 * 48000)) / 48000
        return (amp * np.sin(2 * np.pi * 220 * t)).astype("float32")

    def save(self, audio, path):
        import wave

        import numpy as np

        pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(48000)
            w.writeframes(pcm.tobytes())


@needs_ffmpeg
def test_multivoice_mix_levels_and_loudness(tmp_path, monkeypatch):
    monkeypatch.setattr(tts, "get_vieneu_model", lambda: _FakeVieneu())
    turns = [("A", f"Câu số {i} của A.") if i % 2 else ("B", f"Câu số {i} của B.") for i in range(12)]
    out = tmp_path / "mv.mp3"
    ok = tts._render_multivoice_numpy(
        turns, out, {"A": "loud", "B": "quiet"}, "vieneu",
        speed=1.0, silence_sentence=0.1, silence_turn=0.2, bitrate="96k",
    )
    assert ok and out.exists()
    m = tts.measure_loudness(out)
    assert abs(float(m["input_i"]) - tts.LOUDNORM_TARGET_I) <= 1.0


@needs_ffmpeg
def test_multivoice_fails_when_too_many_segments_drop(tmp_path, monkeypatch):
    monkeypatch.setattr(tts, "get_vieneu_model", lambda: _FakeVieneu(fail_on="LỖI"))
    turns = [("A", "Câu tốt."), ("B", "LỖI một."), ("A", "LỖI hai."), ("B", "Câu tốt nữa.")]
    out = tmp_path / "mv.mp3"
    ok = tts._render_multivoice_numpy(
        turns, out, {"A": "loud", "B": "quiet"}, "vieneu",
        speed=1.0, silence_sentence=0.1, silence_turn=0.2, bitrate="96k",
    )
    assert ok is False
    assert not out.exists()


def test_pronunciation_rules():
    fix = tts.apply_pronunciation_rules
    assert fix("tăng 10x") == "tăng 10 lần"
    assert fix("lãi $2.5 billion") == "lãi 2,5 tỷ đô la"
    assert fix("vốn $5M") == "vốn 5 triệu đô la"
    assert fix("Apple vs Google") == "Apple so với Google"
    assert fix("đầu tư R&D") == "đầu tư nghiên cứu và phát triển"
    assert fix("e.g. sách nói") == "ví dụ sách nói"
    # Không đụng chữ thường
    assert fix("xã hội xoay vần") == "xã hội xoay vần"


def test_resolution_tokens_not_read_as_minutes():
    fix = tts.apply_pronunciation_rules
    assert fix("độ phân giải 1080p.") == "độ phân giải 1080 pi."
    assert fix("720P và 1440p") == "720 pi và 1440 pi"
    assert fix(fix("1080p")) == "1080 pi"
    # Không đụng thời lượng, mã định danh, URL
    assert fix("chờ 10p") == "chờ 10p"
    assert fix("10 phút") == "10 phút"
    assert fix("mã a1080p") == "mã a1080p"
    assert fix("https://x.com/1080p/a") == "https://x.com/1080p/a"
    assert fix("file-1080p.mp4") == "file-1080p.mp4"


def test_prepare_tts_text_applies_resolution_rule():
    assert "1080 pi" in tts.prepare_tts_text("Video 1080p rất nét")


@needs_ffmpeg
def test_write_mp3_chapters_round_trip(tmp_path):
    src = tmp_path / "in.wav"
    out = tmp_path / "ep.mp3"
    _make_quiet_speechlike_wav(src, seconds=12)
    assert tts.encode_final_mp3(src, out, speed=1.0, loudnorm=False)

    ok = tts.write_mp3_chapters(
        out,
        [(0.0, "Giới thiệu"), (4.0, "Nội dung gốc"), (9.5, "Góc nhìn phản biện; mở rộng")],
        title="Tập 1", artist="Hearo", album="Sách nói",
    )
    assert ok
    import json as _json

    probe = _json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_chapters", "-show_format", "-of", "json", str(out)],
        capture_output=True, text=True, check=True,
    ).stdout)
    titles = [c["tags"]["title"] for c in probe["chapters"]]
    assert titles == ["Giới thiệu", "Nội dung gốc", "Góc nhìn phản biện; mở rộng"]
    assert abs(float(probe["chapters"][1]["start_time"]) - 4.0) < 0.01
    assert probe["format"]["tags"]["title"] == "Tập 1"


@needs_ffmpeg
def test_multivoice_reports_turn_starts(tmp_path, monkeypatch):
    monkeypatch.setattr(tts, "get_vieneu_model", lambda: _FakeVieneu())
    turns = [("HOST", "Chào."), ("S1", "Một."), ("S1", "Hai."), ("HOST", "Kết.")]
    starts: list = []
    ok = tts._render_multivoice_numpy(
        turns, tmp_path / "mv.mp3", {"HOST": "loud", "S1": "quiet"}, "vieneu",
        speed=2.0, silence_sentence=0.1, silence_turn=0.2, bitrate="96k", turn_starts=starts,
    )
    assert ok
    assert [s for s, _ in starts] == ["HOST", "S1", "S1", "HOST"]
    # Mỗi lượt 0.5s audio; lượt 2 bắt đầu sau 0.5s + 0.2s lặng, chia tốc độ 2x
    assert abs(starts[1][1] - 0.35) < 1e-6
    assert starts == sorted(starts, key=lambda x: x[1])


def test_resolution_rule_skips_url_query():
    fix = tts.apply_pronunciation_rules
    assert fix("https://x.com/watch?q=1080p") == "https://x.com/watch?q=1080p"
    assert fix("clip?resolution=1080p&a=1") == "clip?resolution=1080p&a=1"
    assert fix("page#1080p") == "page#1080p"
