"""Nhận diện người nói theo GIỌNG THẬT (speaker diarization) cho video YouTube.

Phân vai từ chữ (speakers.py) chỉ đoán được chỗ đổi người nói; với video nhiều
người hoặc dựng xen kẽ, đoán từ chữ sai rất nhiều. Module này nghe audio để trả
về các đoạn [start, end, cụm_giọng], sau đó speakers.turns_from_diarization()
ghép với transcript có mốc thời gian.

- Dùng sherpa-onnx (ONNX, chạy CPU, không cần token): phân đoạn bằng pyannote
  segmentation-3.0 + embedding WeSpeaker ResNet34 (tiếng Anh).
- Model (~33 MB) tự tải về ~/.cache/hearo/diarization ở lần chạy đầu.
- Giới tính của từng cụm đo bằng cao độ giọng (F0) — đáng tin hơn LLM đoán từ chữ.
- Không có sherpa-onnx / tải model lỗi / HEARO_DIARIZATION=off → trả None để
  pipeline quay về cách phân vai từ chữ.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Sequence

import numpy as np

SAMPLE_RATE = 16000

_RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
SEGMENTATION_URL = f"{_RELEASES}/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
EMBEDDING_URL = f"{_RELEASES}/speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx"

# Khoảng cách tối đa để gộp hai cụm giọng (lớn hơn → ít người nói hơn).
DEFAULT_CLUSTER_THRESHOLD = 0.5

# Ngưỡng cao độ (Hz): giọng nam trung bình ~85-155, nữ ~165-255.
MALE_MAX_F0 = 155.0
FEMALE_MIN_F0 = 175.0
_PITCH_SAMPLE_SEC = 60.0
PITCH_STEP = 0.2   # độ phân giải của pitch_track (giây)

_PROJECT_DIR = Path(__file__).resolve().parents[3]
CACHE_DIR = _PROJECT_DIR / "processing" / "diarization"


def model_dir() -> Path:
    return Path(os.environ.get("HEARO_DIARIZATION_MODELS") or Path.home() / ".cache" / "hearo" / "diarization")


@dataclass
class DiarSegment:
    start: float     # giây, theo video gốc
    end: float
    speaker: int     # chỉ số cụm giọng


@dataclass
class DiarizationResult:
    segments: list[DiarSegment] = field(default_factory=list)
    genders: dict[int, str] = field(default_factory=dict)     # cụm → male|female|unknown
    pitch_hz: dict[int, float] = field(default_factory=dict)  # cụm → F0 trung vị
    elapsed_sec: float = 0.0
    # Cao độ theo thời gian: pitch_track[i] là F0 (Hz, 0 = không có giọng) của ô
    # [pitch_start + i*PITCH_STEP, +PITCH_STEP). Dùng để tách cụm lẫn nam/nữ.
    pitch_start: float = 0.0
    pitch_track: list[float] = field(default_factory=list)

    def f0_between(self, start: float, end: float) -> float | None:
        """F0 trung vị trong [start, end] theo pitch_track (None nếu không có giọng)."""
        if not self.pitch_track:
            return None
        a = max(0, int((start - self.pitch_start) / PITCH_STEP))
        b = min(len(self.pitch_track), int(np.ceil((end - self.pitch_start) / PITCH_STEP)))
        vals = [v for v in self.pitch_track[a:b] if v > 0]
        return float(np.median(vals)) if vals else None

    @property
    def num_speakers(self) -> int:
        return len({s.speaker for s in self.segments})

    def to_json(self) -> str:
        return json.dumps({
            "segments": [asdict(s) for s in self.segments],
            "genders": {str(k): v for k, v in self.genders.items()},
            "pitch_hz": {str(k): v for k, v in self.pitch_hz.items()},
            "elapsed_sec": self.elapsed_sec,
            "pitch_start": self.pitch_start,
            "pitch_track": self.pitch_track,
        })

    @classmethod
    def from_json(cls, raw: str) -> "DiarizationResult":
        data = json.loads(raw)
        return cls(
            segments=[DiarSegment(**s) for s in data.get("segments", [])],
            genders={int(k): v for k, v in data.get("genders", {}).items()},
            pitch_hz={int(k): float(v) for k, v in data.get("pitch_hz", {}).items()},
            elapsed_sec=float(data.get("elapsed_sec", 0.0)),
            pitch_start=float(data.get("pitch_start", 0.0)),
            pitch_track=[float(v) for v in data.get("pitch_track", [])],
        )


def diarization_enabled() -> bool:
    if os.environ.get("HEARO_DIARIZATION", "auto").strip().lower() in ("off", "0", "false", "no"):
        return False
    # find_spec thay vì import: không nạp thư viện native vào tiến trình chính.
    import importlib.util

    return importlib.util.find_spec("sherpa_onnx") is not None


# ── Model ──

def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"   📥 [diarization] Đang tải model {url.rsplit('/', 1)[-1]}...")
    with urllib.request.urlopen(url, timeout=120) as resp, open(tmp, "wb") as fh:
        while chunk := resp.read(1 << 20):
            fh.write(chunk)
    tmp.replace(dest)


def ensure_models() -> tuple[Path, Path]:
    """Trả (model phân đoạn, model embedding); tải về nếu chưa có."""
    root = model_dir()
    seg = root / "pyannote-segmentation-3.0.onnx"
    emb = root / "wespeaker_en_voxceleb_resnet34_LM.onnx"
    if not seg.exists():
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "seg.tar.bz2"
            _download(SEGMENTATION_URL, archive)
            with tarfile.open(archive) as tar:
                member = next(m for m in tar.getmembers() if m.name.endswith("/model.onnx"))
                src = tar.extractfile(member)
                if src is None:
                    raise RuntimeError("Gói model phân đoạn không có model.onnx")
                seg.parent.mkdir(parents=True, exist_ok=True)
                part = seg.with_suffix(".onnx.part")
                part.write_bytes(src.read())
                part.replace(seg)
    if not emb.exists():
        _download(EMBEDDING_URL, emb)
    return seg, emb


# ── Audio ──

def load_audio_16k(audio_path: Path, start: float = 0.0, end: float | None = None) -> np.ndarray:
    """Giải mã (một đoạn) audio thành float32 mono 16 kHz bằng ffmpeg."""
    cmd = ["ffmpeg", "-v", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    if end is not None:
        cmd += ["-to", f"{end:.3f}"]
    cmd += ["-i", str(audio_path), "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"]
    proc = subprocess.run(cmd, capture_output=True, check=True)
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def _frame_f0(samples: np.ndarray, sr: int = SAMPLE_RATE, hop_sec: float = 0.02) -> np.ndarray:
    """F0 từng khung 40 ms (NaN ở khung không có giọng), bằng tự tương quan.

    Không cần librosa. Xử lý theo lô để audio dài không tốn quá nhiều bộ nhớ.
    """
    frame = int(0.04 * sr)
    hop = int(hop_sec * sr)
    if len(samples) < frame:
        return np.full(0, np.nan)
    n = 1 + (len(samples) - frame) // hop
    lo, hi = int(sr / 350), int(sr / 70)
    window_fn = np.hanning(frame)[None, :]
    out = np.full(n, np.nan)
    # Ngưỡng năng lượng tính trên toàn bộ audio, không theo từng lô.
    rms_all = np.sqrt(np.convolve(samples.astype(np.float64) ** 2, np.ones(frame) / frame, "valid")[::hop][:n])
    if not rms_all.any():
        return out
    loud = rms_all > 0.3 * np.percentile(rms_all, 90)
    for b0 in range(0, n, 4096):
        idx_frames = np.arange(b0, min(n, b0 + 4096))
        idx_frames = idx_frames[loud[idx_frames]]
        if not len(idx_frames):
            continue
        frames = samples[(idx_frames * hop)[:, None] + np.arange(frame)[None, :]].astype(np.float64)
        frames -= frames.mean(axis=1, keepdims=True)
        frames *= window_fn
        spec = np.fft.rfft(frames, n=2 * frame, axis=1)
        ac = np.fft.irfft(np.abs(spec) ** 2, axis=1)[:, :frame]
        ac /= np.maximum(ac[:, :1], 1e-12)
        window = ac[:, lo:hi]
        peak = window.max(axis=1)
        for k in np.nonzero(peak > 0.45)[0]:
            row, m = window[k], peak[k]
            # Ưu tiên chu kỳ ngắn nhất gần bằng đỉnh cao nhất để tránh nhầm quãng tám,
            # rồi leo tới đỉnh cục bộ và nội suy parabol cho chính xác.
            i = int(np.argmax(row >= 0.9 * m))
            while i + 1 < len(row) and row[i + 1] > row[i]:
                i += 1
            shift = 0.0
            if 0 < i < len(row) - 1:
                a, b, c = row[i - 1], row[i], row[i + 1]
                denom = a - 2 * b + c
                if denom:
                    shift = 0.5 * (a - c) / denom
            out[idx_frames[k]] = sr / (i + lo + shift)
    return out


def estimate_f0(samples: np.ndarray, sr: int = SAMPLE_RATE) -> float | None:
    """F0 trung vị của các khung có giọng (None nếu quá ít khung có giọng)."""
    f0 = _frame_f0(samples, sr)
    voiced = f0[~np.isnan(f0)]
    if len(voiced) < 10:
        return None
    return float(np.median(voiced))


def pitch_track(samples: np.ndarray, sr: int = SAMPLE_RATE) -> list[float]:
    """F0 trung vị theo từng ô PITCH_STEP giây (0 = không có giọng)."""
    hop_sec = 0.02
    f0 = _frame_f0(samples, sr, hop_sec)
    per_cell = int(round(PITCH_STEP / hop_sec))
    track: list[float] = []
    for i in range(0, len(f0), per_cell):
        cell = f0[i:i + per_cell]
        cell = cell[~np.isnan(cell)]
        track.append(round(float(np.median(cell)), 1) if len(cell) >= 2 else 0.0)
    return track


def gender_from_f0(f0: float | None) -> str:
    if f0 is None:
        return "unknown"
    if f0 < MALE_MAX_F0:
        return "male"
    if f0 > FEMALE_MIN_F0:
        return "female"
    return "unknown"


def speaker_pitch(
    samples: np.ndarray,
    segments: Sequence[DiarSegment],
    offset: float = 0.0,
    sr: int = SAMPLE_RATE,
) -> dict[int, float | None]:
    """F0 trung vị của từng cụm, lấy tối đa ~60 s giọng mỗi cụm."""
    chunks: dict[int, list[np.ndarray]] = {}
    taken: dict[int, float] = {}
    for seg in sorted(segments, key=lambda s: s.end - s.start, reverse=True):
        if taken.get(seg.speaker, 0.0) >= _PITCH_SAMPLE_SEC:
            continue
        a = max(0, int((seg.start - offset) * sr))
        b = min(len(samples), int((seg.end - offset) * sr))
        if b - a < int(0.3 * sr):
            continue
        chunks.setdefault(seg.speaker, []).append(samples[a:b])
        taken[seg.speaker] = taken.get(seg.speaker, 0.0) + (b - a) / sr
    return {
        spk: estimate_f0(np.concatenate(parts), sr) for spk, parts in chunks.items()
    }


# ── Diarization ──

def diarize_samples(
    samples: np.ndarray,
    offset: float = 0.0,
    num_speakers: int | None = None,
    threshold: float | None = None,
) -> list[DiarSegment]:
    import sherpa_onnx

    seg_model, emb_model = ensure_models()
    threads = max(1, min(8, (os.cpu_count() or 4) // 2))
    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(seg_model)),
            num_threads=threads,
        ),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(emb_model), num_threads=threads),
        clustering=sherpa_onnx.FastClusteringConfig(
            num_clusters=num_speakers or -1,
            threshold=threshold if threshold is not None else float(
                os.environ.get("HEARO_DIARIZATION_THRESHOLD", DEFAULT_CLUSTER_THRESHOLD)
            ),
        ),
        min_duration_on=0.3,
        min_duration_off=0.5,
    )
    if not config.validate():
        raise RuntimeError("Cấu hình sherpa-onnx diarization không hợp lệ")
    sd = sherpa_onnx.OfflineSpeakerDiarization(config)
    result = sd.process(samples).sort_by_start_time()
    return [DiarSegment(start=r.start + offset, end=r.end + offset, speaker=int(r.speaker)) for r in result]


def diarize_audio(
    audio_path: Path,
    offset: float = 0.0,
    end: float | None = None,
    num_speakers: int | None = None,
) -> DiarizationResult:
    """Nhận diện người nói trong đoạn [offset, end] của file audio (mốc trả về theo file gốc)."""
    t0 = time.time()
    samples = load_audio_16k(audio_path, offset, end)
    segments = diarize_samples(samples, offset=offset, num_speakers=num_speakers)
    pitch = speaker_pitch(samples, segments, offset=offset)
    return DiarizationResult(
        segments=segments,
        genders={spk: gender_from_f0(f0) for spk, f0 in pitch.items()},
        pitch_hz={spk: round(f0, 1) for spk, f0 in pitch.items() if f0 is not None},
        elapsed_sec=round(time.time() - t0, 1),
        pitch_start=offset,
        pitch_track=pitch_track(samples),
    )


def _diarize_in_subprocess(
    audio_path: Path,
    offset: float,
    end: float | None,
    num_speakers: int | None,
) -> DiarizationResult:
    """Chạy diarize_audio trong tiến trình con.

    sherpa-onnx và ctranslate2 (faster-whisper) cùng nạp trong một tiến trình
    thỉnh thoảng làm tiến trình abort lúc thoát (libc++ recursive_mutex). Tách
    riêng thì bot chạy lâu dài không bị kéo theo, và lỗi native chỉ làm hỏng
    bước nhận giọng (pipeline quay về phân vai từ chữ).
    """
    src_dir = str(Path(__file__).resolve().parents[2])
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [src_dir, os.environ.get("PYTHONPATH")]))}
    cmd = [sys.executable, "-m", "ebook_translator.core.diarization", str(audio_path), str(offset),
           "" if end is None else str(end), str(num_speakers or 0)]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=3 * 3600)
    if proc.stderr.strip():
        print(proc.stderr.strip(), file=sys.stderr)
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
    if not lines:
        raise RuntimeError(f"tiến trình nhận giọng thoát mã {proc.returncode}")
    return DiarizationResult.from_json(lines[-1])


def _cache_path(video_id: str, keep_ranges) -> Path:
    key = hashlib.sha1(repr([(s, e) for s, e in (keep_ranges or [])]).encode()).hexdigest()[:10]
    return CACHE_DIR / f"diar_{video_id}_{key}.json"


def diarize_video(
    url: str,
    video_id: str,
    keep_ranges=None,
    cookiefile: str | None = None,
    num_speakers: int | None = None,
) -> DiarizationResult | None:
    """Tải audio phần video đã chọn và nhận diện người nói. None nếu không làm được.

    Kết quả được cache theo video + khoảng thời gian, nên render lại không phải
    tải và nghe lại. Audio tạm bị xoá ngay sau khi xong.
    """
    if not diarization_enabled():
        print("ℹ️ [diarization] Tắt hoặc chưa cài sherpa-onnx — phân vai từ chữ.", file=sys.stderr)
        return None

    cache = _cache_path(video_id, keep_ranges)
    if cache.exists():
        try:
            return DiarizationResult.from_json(cache.read_text(encoding="utf-8"))
        except Exception:
            pass

    from ebook_translator.core.youtube import _find_youtube_cookiefile, audio_span, download_audio

    audio_path: Path | None = None
    try:
        audio_path = download_audio(url, cookiefile or _find_youtube_cookiefile(), video_id=video_id)
        start, end = audio_span(keep_ranges)
        print("   🎧 [diarization] Đang nhận diện người nói từ giọng thật...")
        result = _diarize_in_subprocess(audio_path, start, end, num_speakers)
    except Exception as e:
        print(f"⚠️ [diarization] Không nhận diện được người nói từ audio: {e}", file=sys.stderr)
        return None
    finally:
        if audio_path is not None:
            audio_path.unlink(missing_ok=True)

    print(
        f"   ✅ [diarization] {result.num_speakers} giọng, {len(result.segments)} đoạn, "
        f"{result.elapsed_sec:.0f}s · cao độ: "
        + ", ".join(f"#{k}={v:.0f}Hz" for k, v in sorted(result.pitch_hz.items()))
    )
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache.write_text(result.to_json(), encoding="utf-8")
    return result


if __name__ == "__main__":
    # Dùng bởi _diarize_in_subprocess: in kết quả JSON ra stdout (dòng cuối).
    _audio, _start, _end, _n = sys.argv[1:5]
    _res = diarize_audio(
        Path(_audio), offset=float(_start), end=float(_end) if _end else None,
        num_speakers=int(_n) or None,
    )
    sys.stdout.write(_res.to_json() + "\n")
    sys.stdout.flush()
    os._exit(0)   # bỏ qua destructor native lúc thoát
