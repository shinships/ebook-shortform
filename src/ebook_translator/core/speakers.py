"""Module phân vai người nói (speaker attribution) cho transcript video.

Nguyên tắc cốt lõi: **LLM không bao giờ được viết lại transcript.** LLM chỉ trả
về *chỉ số câu* nơi đổi người nói, còn việc tái dựng lượt nói là thuần tất định.
Nhờ vậy tổng số ký tự sau khi phân vai luôn bằng transcript gốc — điều kiện bắt
buộc của chế độ "podcast đầy đủ theo script gốc".

Bốn nhánh nhận diện (thử theo thứ tự, dừng ở nhánh đầu tiên khớp):
1. `name_labels` — script gốc do người dùng soạn sẵn dạng "Tên: nội dung" ở đầu
   mỗi lượt (không cần LLM để tách lượt). Nhãn tên bị BỎ khỏi nội dung đọc —
   đây là điểm khác biệt duy nhất so với bất biến "không mất chữ" gốc, được
   bù trừ tường minh (xem `_turns_from_name_labels`).
2. `markers` — phụ đề có marker đổi lượt ">>" (giữ lại bởi youtube.py). Chắc chắn
   nhất; LLM chỉ được gọi để đặt tên và suy giới tính cho từng vai.
3. `llm`     — không có marker/nhãn: đánh số câu rồi hỏi LLM chỗ nào đổi vai.
4. `single`  — chỉ một người nói; bỏ qua toàn bộ logic casting.
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from ebook_translator.core.llm import LLMClient

# Cửa sổ đưa vào LLM mỗi lần (ký tự). Đủ nhỏ để model giữ được độ chính xác về
# chỉ số câu, đủ lớn để không tốn quá nhiều lượt gọi.
_WINDOW_CHARS = 15000

# Dưới ngưỡng này thì coi như độc thoại, không bõ công phân vai.
_MIN_TURNS_FOR_MULTI = 2

_HOST_HINTS = ("host", "mc", "người dẫn", "interviewer", "dẫn chương trình")


@dataclass
class Speaker:
    """Một người nói trong video."""

    id: str
    name: str = ""
    gender: str = "unknown"      # "male" | "female" | "unknown"
    role: str = "guest"          # "host" | "guest"
    confidence: float = 0.0

    @property
    def display(self) -> str:
        return self.name or self.id


@dataclass
class Cue:
    """Một dòng transcript có mốc thời gian (giây, tính theo video gốc)."""

    start: float
    end: float
    text: str
    turn_start: bool = False                 # dòng mở đầu bằng marker ">>"
    word_starts: list[float] | None = None   # mốc từng từ (khớp text.split()), nếu có


@dataclass
class SpeakerPlan:
    """Kết quả phân vai: danh sách vai + các lượt nói đã tách."""

    speakers: list[Speaker] = field(default_factory=list)
    turns: list[tuple[str, str]] = field(default_factory=list)
    source: str = "single"       # "name_labels" | "audio" | "markers" | "llm" | "single"
    # Mốc bắt đầu (giây, theo video gốc) của từng lượt — chỉ có với nhánh audio.
    turn_times: list[float] = field(default_factory=list)
    # Tỉ lệ thời lượng nói của từng vai (0-1), theo số ký tự nếu không có audio.
    talk_share: dict[str, float] = field(default_factory=dict)
    # Vai nào có giới tính đo từ cao độ giọng (đáng tin hơn LLM đoán).
    voice_measured: set[str] = field(default_factory=set)
    dropped_backchannels: int = 0

    @property
    def is_multi(self) -> bool:
        return len(self.speakers) > 1

    def by_id(self, speaker_id: str) -> Speaker | None:
        return next((s for s in self.speakers if s.id == speaker_id), None)

    def gender_roster(self, default_gender: str = "male") -> dict[str, str]:
        """Roster {speaker_id: gender} để đưa thẳng vào tts.pick_voices_for_cast().

        Xếp theo thời lượng nói giảm dần: khi engine ít giọng (ZeroTTS có 4 giọng
        mỗi giới), người nói nhiều nhất được nhận giọng riêng trước.
        """
        ordered = sorted(
            self.speakers,
            key=lambda s: -self.talk_share.get(s.id, 0.0),
        )
        return {
            s.id: (s.gender if s.gender in ("male", "female") else default_gender)
            for s in ordered
        }

    def total_chars(self) -> int:
        return sum(len(t) for _, t in self.turns)


# ── Tiện ích ──

def _split_sentences(text: str) -> list[str]:
    """Tách câu, giữ nguyên toàn bộ ký tự (không nuốt chữ)."""
    parts = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    return [p for p in (s.strip() for s in parts) if p]


def _strip_json_fence(raw: str) -> str:
    """Bóc rào ```json ... ``` nếu model trả kèm."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    text = _strip_json_fence(raw)
    try:
        return json.loads(text)
    except Exception:
        pass
    # Cứu vãn: lấy khối {...} dài nhất trong output
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except Exception:
            return None
    return None


def _normalize_gender(value: Any) -> str:
    val = str(value or "").strip().lower()
    if val in ("male", "nam", "m", "man"):
        return "male"
    if val in ("female", "nữ", "nu", "f", "woman"):
        return "female"
    return "unknown"


def _merge_adjacent(turns: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Gộp các lượt liền kề của cùng một người nói."""
    merged: list[tuple[str, str]] = []
    for speaker_id, text in turns:
        text = text.strip()
        if not text:
            continue
        if merged and merged[-1][0] == speaker_id:
            merged[-1] = (speaker_id, f"{merged[-1][1]} {text}".strip())
        else:
            merged.append((speaker_id, text))
    return merged


# ── Nhánh 1: tách theo marker ">>" ──

def _turns_from_markers(text: str) -> list[tuple[str, str]]:
    """Tách lượt nói theo marker ">>", gán luân phiên S1/S2/... theo thứ tự xuất hiện.

    Marker chỉ cho biết "đổi người nói", không cho biết là AI. Với hội thoại 2
    người (đại đa số phỏng vấn) thì luân phiên là đúng; LLM ở bước sau sẽ gộp lại
    nếu thực tế chỉ có 1 người hoặc nhiều hơn 2.
    """
    chunks = [c.strip() for c in re.split(r"\s*>>+\s*", text) if c.strip()]
    if len(chunks) < _MIN_TURNS_FOR_MULTI:
        return []
    return [(f"S{(i % 2) + 1}", chunk) for i, chunk in enumerate(chunks)]


# ── Nhánh 0: tách theo nhãn "Tên: nội dung" (script gốc soạn sẵn) ──

# Nhãn tên: tối đa 40 ký tự trước dấu ':', không xuống dòng bên trong nhãn.
_NAME_LABEL_RE = re.compile(r"^\s*([^\n:：]{1,40}):\s*(.+)$", re.DOTALL)
_MAX_LABEL_CAST = 6           # quá số này là header/mục lục, không phải dàn diễn viên
_MIN_LABELED_TURNS = 3         # cần đủ lượt để chắc đây là hội thoại, không phải tiêu đề lẻ


def _turns_from_name_labels(text: str) -> tuple[list[tuple[str, str]], int, dict[str, str]]:
    """Tách lượt nói theo nhãn 'Tên: nội dung' ở đầu mỗi đoạn.

    Khác với nhánh markers/llm, nhánh này CHỦ ĐỘNG bỏ nhãn tên khỏi nội dung —
    đúng yêu cầu "đọc script gốc nhưng bỏ tên người ở đầu mỗi lượt". Trả thêm
    số ký tự nhãn đã lược bỏ để detect_speakers() cộng bù khi kiểm tra bất biến
    không mất chữ (nhãn không phải nội dung mất mát, mà là nhãn được lược có
    chủ đích), cùng ánh xạ speaker_id → tên hiển thị gốc (khỏi phải hỏi lại LLM).
    """
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    if len(blocks) < _MIN_TURNS_FOR_MULTI:
        blocks = [b.strip() for b in text.split("\n") if b.strip()]
    if len(blocks) < _MIN_TURNS_FOR_MULTI:
        return [], 0, {}

    parsed: list[tuple[str, str]] = []   # (nhãn hoặc "", nội dung)
    for block in blocks:
        m = _NAME_LABEL_RE.match(block)
        if m:
            parsed.append((m.group(1).strip(), m.group(2).strip()))
        else:
            parsed.append(("", block))

    labeled = [(label, body) for label, body in parsed if label]
    if len(labeled) < _MIN_LABELED_TURNS or len(labeled) < int(len(parsed) * 0.6):
        return [], 0, {}

    names_seen: list[str] = []
    for label, _ in labeled:
        key = label.lower()
        if key not in names_seen:
            names_seen.append(key)
    if len(names_seen) > _MAX_LABEL_CAST or len(names_seen) < _MIN_TURNS_FOR_MULTI:
        return [], 0, {}

    name_to_id: dict[str, str] = {}
    id_to_display: dict[str, str] = {}
    turns: list[tuple[str, str]] = []
    stripped_chars = 0
    for label, body in parsed:
        if not label:
            # Đoạn tiếp nối không có nhãn riêng (vd. xuống dòng giữa lượt nói) —
            # gộp vào lượt liền trước thay vì đánh rơi.
            if turns:
                prev_id, prev_body = turns[-1]
                turns[-1] = (prev_id, f"{prev_body} {body}".strip())
            continue
        key = label.lower()
        if key not in name_to_id:
            name_to_id[key] = f"S{len(name_to_id) + 1}"
            id_to_display[name_to_id[key]] = label
        sid = name_to_id[key]
        turns.append((sid, body))
        # +1 cho dấu ':'. PHẢI đếm nhãn sau khi bỏ khoảng trắng nội bộ (vd. "Fei-Fei
        # Li", "Andrew Huberman") vì bất biến "không mất chữ" ở detect_speakers() so
        # sánh trên bản đã strip toàn bộ whitespace (_norm()); đếm len(label) thô sẽ
        # đếm dư mỗi khoảng trắng trong tên, khiến turn_chars > original_chars một
        # lượng đúng bằng số khoảng trắng trong các nhãn tên. Với mọi tên có nhãn từ
        # 2 từ trở lên (gần như mọi tên người thật), lệch này khiến bất biến luôn
        # false-fail và detect_speakers() ÂM THẦM quay về single-speaker — toàn bộ
        # hội thoại 2 vai bị gộp và đọc bởi MỘT giọng duy nhất kèm nguyên nhãn tên
        # chưa gỡ trong nội dung.
        stripped_chars += len(re.sub(r"\s+", "", label)) + 1

    return turns, stripped_chars, id_to_display


# ── Nhánh audio: ghép transcript có mốc thời gian với kết quả nhận giọng ──

_SENTENCE_END_CHARS = ".?!…"
_MIN_RUN_SEC = 1.0            # đoạn đổi người ngắn hơn thế (giữa câu) coi như nhiễu
_MIN_RUN_WORDS = 3
_SNAP_WORDS = 8               # dời ranh giới về dấu kết câu gần nhất trong phạm vi này
_TINY_CLUSTER_SEC = 10.0      # cụm giọng nói ít hơn thế thường là một người bị tách đôi
_TINY_CLUSTER_SHARE = 0.04
_GENDER_SPLIT_SHARE = 0.2     # cụm lẫn nam/nữ: phần thiểu số ≥ 20% thì tách thành vai riêng
_GENDER_SPLIT_MIN_SEC = 5.0


@dataclass
class _Word:
    text: str
    start: float
    end: float
    boundary: bool = False    # có marker ">>" ngay trước từ này


@dataclass
class AlignedTurns:
    turns: list[tuple[str, str]]
    turn_times: list[float]
    talk_share: dict[str, float]
    genders: dict[str, str]           # đo từ cao độ giọng
    pitch_hz: dict[str, float]


def _ends_sentence(token: str) -> bool:
    return token.rstrip("\"')]»”’").endswith(tuple(_SENTENCE_END_CHARS))


def _expand_words(cues: list[Cue]) -> list[_Word]:
    """Trải cue thành từng từ có mốc thời gian (nội suy theo độ dài chữ nếu thiếu)."""
    words: list[_Word] = []
    pending_boundary = False
    for cue in cues:
        tokens = cue.text.split()
        if not tokens:
            continue
        if cue.word_starts and len(cue.word_starts) == len(tokens):
            starts = [max(cue.start, t) for t in cue.word_starts]
        else:
            total = sum(len(t) + 1 for t in tokens)
            dur = max(0.0, cue.end - cue.start)
            starts, acc = [], 0
            for t in tokens:
                starts.append(cue.start + dur * acc / total)
                acc += len(t) + 1
        for j, tok in enumerate(tokens):
            boundary = (j == 0 and cue.turn_start) or pending_boundary
            pending_boundary = False
            if tok.startswith(">>"):
                tok = tok.lstrip(">")
                if not tok:
                    pending_boundary = True
                    continue
                boundary = True
            end = starts[j + 1] if j + 1 < len(tokens) else max(cue.end, starts[j])
            words.append(_Word(tok, starts[j], max(end, starts[j]), boundary))
    return words


def _label_words(words: list[_Word], segments, max_gap: float = 1.0) -> list[int]:
    """Gán mỗi từ cho cụm giọng chồng lấn nhiều nhất (hoặc gần nhất trong max_gap)."""
    import numpy as np

    if not segments:
        return []
    seg_s = np.array([s.start for s in segments])
    seg_e = np.array([s.end for s in segments])
    seg_k = np.array([s.speaker for s in segments])
    labels: list[int | None] = []
    for w in words:
        overlap = np.minimum(seg_e, w.end) - np.maximum(seg_s, w.start)
        best = int(np.argmax(overlap))
        if overlap[best] > 0:
            labels.append(int(seg_k[best]))
            continue
        dist = np.maximum(seg_s - w.end, w.start - seg_e)
        near = int(np.argmin(dist))
        labels.append(int(seg_k[near]) if dist[near] <= max_gap else None)
    # Từ không thuộc cụm nào: theo người nói liền trước (hoặc liền sau ở đầu).
    first = next((lb for lb in labels if lb is not None), int(seg_k[0]))
    prev = first
    out = []
    for lb in labels:
        prev = lb if lb is not None else prev
        out.append(prev)
    return out


def _runs(labels: list) -> list[tuple[int, int, Any]]:
    """[(start, end_exclusive, label)] của các đoạn liên tiếp cùng nhãn."""
    runs = []
    i = 0
    while i < len(labels):
        j = i
        while j < len(labels) and labels[j] == labels[i]:
            j += 1
        runs.append((i, j, labels[i]))
        i = j
    return runs


def _absorb_tiny_clusters(words: list[_Word], labels: list) -> list:
    """Cụm nói quá ít (thường là một người bị tách đôi) → nhập vào người nói liền trước."""
    talk: dict[Any, float] = {}
    for w, lb in zip(words, labels):
        talk[lb] = talk.get(lb, 0.0) + (w.end - w.start)
    total = sum(talk.values()) or 1.0
    limit = min(_TINY_CLUSTER_SEC, _TINY_CLUSTER_SHARE * total)
    tiny = {lb for lb, sec in talk.items() if sec < limit}
    if not tiny or len(tiny) == len(talk):
        return labels
    out = list(labels)
    fallback = next(lb for lb in out if lb not in tiny)
    prev = fallback
    for i, lb in enumerate(out):
        if lb in tiny:
            out[i] = prev
        else:
            prev = lb
    return out


def _smooth_runs(words: list[_Word], labels: list) -> list:
    """Nhập các đoạn đổi người quá ngắn nằm giữa câu vào lượt bên cạnh."""
    labels = list(labels)
    changed = True
    while changed:
        changed = False
        runs = _runs(labels)
        if len(runs) < 2:
            break
        for k, (a, b, lb) in enumerate(runs):
            dur = words[b - 1].end - words[a].start
            if dur >= _MIN_RUN_SEC and b - a >= _MIN_RUN_WORDS:
                continue
            starts_clean = a == 0 or _ends_sentence(words[a - 1].text)
            if starts_clean and _ends_sentence(words[b - 1].text):
                continue   # câu trọn vẹn ngắn ("Chào Mark.") là lượt thật
            if k == 0:
                target = runs[k + 1][2]
            elif k == len(runs) - 1:
                target = runs[k - 1][2]
            elif starts_clean:
                target = runs[k + 1][2]   # mở đầu câu mới → thuộc câu phía sau
            else:
                target = runs[k - 1][2]   # nối tiếp câu trước
            labels[a:b] = [target] * (b - a)
            changed = True
            break
    return labels


def _snap_to_sentences(words: list[_Word], labels: list) -> list:
    """Dời ranh giới đổi người về dấu kết câu gần nhất (±_SNAP_WORDS từ)."""
    labels = list(labels)
    for a, b, lb in _runs(labels)[1:]:
        if _ends_sentence(words[a - 1].text) or words[a].boundary:
            continue
        prev_start = next(i for i in range(a - 1, -1, -1) if i == 0 or labels[i - 1] != labels[a - 1])
        best = None
        for d in range(1, _SNAP_WORDS + 1):
            back = a - d          # ranh giới mới ở trước từ `back`
            if back > prev_start and _ends_sentence(words[back - 1].text):
                best = back
                break
            fwd = a + d
            if fwd < b and _ends_sentence(words[fwd - 1].text):
                best = fwd
                break
        if best is None:
            continue
        if best < a:
            labels[best:a] = [lb] * (a - best)
        else:
            labels[a:best] = [labels[a - 1]] * (best - a)
    return labels


def _sentence_units(words: list[_Word], labels: list, pause: float = 0.6) -> list[tuple[int, int]]:
    """Chia từ thành đơn vị câu: cắt ở dấu kết câu, chỗ ngắt ≥ pause giây, hoặc chỗ đổi nhãn."""
    units: list[tuple[int, int]] = []
    a = 0
    for i in range(len(words)):
        last = i == len(words) - 1
        if (
            last or labels[i + 1] != labels[i] or _ends_sentence(words[i].text)
            or words[i + 1].start - words[i].end >= pause
        ):
            units.append((a, i + 1))
            a = i + 1
    return units


def _split_mixed_gender(words: list[_Word], labels: list, f0_between) -> list:
    """Cụm giọng lẫn cả câu nam lẫn nữ (embedding kém khi có nhạc nền / giọng AI).

    Xét theo TỪNG CÂU (một lượt có thể lẫn hai người đối đáp nhanh). Phần thiểu
    số đủ lớn → tách thành vai riêng; nhỏ → chuyển sang cụm cùng giới gần nhất
    trước đó (nếu có). Câu không đo được cao độ rõ ràng giữ nguyên.
    """
    from ebook_translator.core.diarization import gender_from_f0

    units = _sentence_units(words, labels)
    unit_gender = [gender_from_f0(f0_between(words[a].start, words[b - 1].end)) for a, b in units]

    by_cluster: dict[Any, dict[str, float]] = {}
    for (a, b), g in zip(units, unit_gender):
        secs = by_cluster.setdefault(labels[a], {})
        secs[g] = secs.get(g, 0.0) + (words[b - 1].end - words[a].start)

    majority: dict[Any, str] = {}
    for lb, secs in by_cluster.items():
        known = {g: v for g, v in secs.items() if g != "unknown"}
        majority[lb] = max(known, key=known.get) if known else "unknown"

    out = list(labels)
    for (a, b), g in zip(units, unit_gender):
        lb = labels[a]
        maj = majority[lb]
        if g == "unknown" or maj == "unknown" or g == maj:
            continue
        minority_sec = by_cluster[lb].get(g, 0.0)
        cluster_sec = sum(by_cluster[lb].values())
        if minority_sec >= _GENDER_SPLIT_MIN_SEC and minority_sec >= _GENDER_SPLIT_SHARE * cluster_sec:
            new_label = f"{lb}{g[0]}"
        else:
            # Cụm cùng giới gần nhất phía trước, không có thì giữ nguyên.
            new_label = next(
                (out[i] for i in range(a - 1, -1, -1)
                 if majority.get(out[i], "unknown") == g and out[i] != lb),
                None,
            )
            if new_label is None:
                continue
        out[a:b] = [new_label] * (b - a)
    return out


def turns_from_diarization(cues: list[Cue], segments, f0_between=None) -> AlignedTurns | None:
    """Ghép transcript có mốc thời gian với kết quả nhận giọng thành các lượt nói.

    Chữ lấy nguyên từ cue nên không mất ký tự nào. Trình tự: gán từ → cụm; marker
    ">>" (nếu có) là ranh giới cứng; nhập cụm quá nhỏ; làm mượt đoạn đổi người
    quá ngắn; tách cụm lẫn nam/nữ theo cao độ; dời ranh giới về dấu kết câu.
    """
    words = _expand_words(cues)
    if not words or not segments:
        return None
    labels = _label_words(words, segments)

    if any(w.boundary for w in words):
        # Phụ đề có marker đổi lượt: ranh giới chắc chắn, chỉ cần danh tính theo đa số thời lượng.
        chunk_starts = [0] + [i for i, w in enumerate(words) if w.boundary and i > 0]
        chunk_starts.append(len(words))
        for a, b in zip(chunk_starts, chunk_starts[1:]):
            votes: dict[Any, float] = {}
            for i in range(a, b):
                votes[labels[i]] = votes.get(labels[i], 0.0) + (words[i].end - words[i].start) + 1e-3
            winner = max(votes, key=votes.get)
            labels[a:b] = [winner] * (b - a)
        labels = _absorb_tiny_clusters(words, labels)
        if f0_between:
            labels = _split_mixed_gender(words, labels, f0_between)
    else:
        labels = _absorb_tiny_clusters(words, labels)
        labels = _smooth_runs(words, labels)
        if f0_between:
            labels = _split_mixed_gender(words, labels, f0_between)
            labels = _smooth_runs(words, labels)
        labels = _snap_to_sentences(words, labels)

    ids: dict[Any, str] = {}
    turns: list[tuple[str, str]] = []
    times: list[float] = []
    talk: dict[str, float] = {}
    spans: dict[str, list[tuple[float, float]]] = {}
    for a, b, lb in _runs(labels):
        sid = ids.setdefault(lb, f"S{len(ids) + 1}")
        turns.append((sid, " ".join(w.text for w in words[a:b])))
        times.append(round(float(words[a].start), 3))
        talk[sid] = talk.get(sid, 0.0) + sum(w.end - w.start for w in words[a:b])
        spans.setdefault(sid, []).append((words[a].start, words[b - 1].end))

    total = sum(talk.values()) or 1.0
    genders: dict[str, str] = {}
    pitch: dict[str, float] = {}
    if f0_between:
        from ebook_translator.core.diarization import gender_from_f0

        for sid, sp in spans.items():
            vals = [v for v in (f0_between(s, e) for s, e in sp) if v]
            if vals:
                vals.sort()
                pitch[sid] = float(vals[len(vals) // 2])
                genders[sid] = gender_from_f0(pitch[sid])
    return AlignedTurns(
        turns=turns,
        turn_times=times,
        talk_share={sid: float(sec / total) for sid, sec in talk.items()},
        genders=genders,
        pitch_hz=pitch,
    )


# ── Bỏ câu đệm ("Yeah.", "Right.") chen giữa lượt dài của người khác ──

BACKCHANNEL_WORDS = frozenset({
    "yeah", "yes", "yep", "yup", "yea", "right", "mm", "mhm", "mm-hmm", "mmhmm", "uh-huh",
    "hmm", "exactly", "sure", "okay", "ok", "wow", "totally", "absolutely", "true", "oh",
    "ah", "uh", "um", "cool", "nice", "great", "interesting", "indeed", "correct", "agreed",
    "definitely", "huh", "ừ", "ừm", "ờ", "vâng", "dạ", "đúng", "rồi", "à", "ồ", "chuẩn",
})


def is_backchannel(text: str) -> bool:
    tokens = [re.sub(r"[^\w-]", "", t.lower()) for t in text.split()]
    tokens = [t for t in tokens if t]
    return 0 < len(tokens) <= 3 and all(t in BACKCHANNEL_WORDS for t in tokens)


def drop_backchannels(
    turns: list[tuple[str, str]],
    times: list[float] | None = None,
) -> tuple[list[tuple[str, str]], list[float], int]:
    """Bỏ lượt chỉ gồm từ đệm kẹp giữa hai lượt của CÙNG một người, rồi nối hai lượt đó."""
    times = list(times) if times else []
    out: list[tuple[str, str]] = []
    out_times: list[float] = []
    dropped = 0
    i = 0
    while i < len(turns):
        sid, text = turns[i]
        if (
            out and i + 1 < len(turns)
            and turns[i + 1][0] == out[-1][0] != sid
            and is_backchannel(text)
        ):
            prev_sid, prev_text = out[-1]
            out[-1] = (prev_sid, f"{prev_text} {turns[i + 1][1]}".strip())
            dropped += 1
            i += 2
            continue
        out.append((sid, text))
        if times:
            out_times.append(times[i])
        i += 1
    return out, out_times, dropped


def _talk_share_by_chars(turns: list[tuple[str, str]]) -> dict[str, float]:
    chars: dict[str, int] = {}
    for sid, text in turns:
        chars[sid] = chars.get(sid, 0) + len(text)
    total = sum(chars.values()) or 1
    return {sid: n / total for sid, n in chars.items()}


# ── Nhánh 2: hỏi LLM chỗ đổi vai ──

_SEGMENT_SYSTEM = (
    "Bạn là chuyên gia phân tích hội thoại. Nhiệm vụ: xác định các vị trí ĐỔI NGƯỜI NÓI "
    "trong một transcript đã được đánh số câu.\n\n"
    "QUY TẮC TUYỆT ĐỐI:\n"
    "1. KHÔNG viết lại, KHÔNG tóm tắt, KHÔNG sửa bất kỳ câu nào. Bạn chỉ trả về CHỈ SỐ CÂU.\n"
    "2. Chỉ đánh dấu câu MỞ ĐẦU một lượt nói mới. Câu đầu tiên (số 0) luôn là mở đầu một lượt.\n"
    "3. Dùng đúng mã người nói trong danh sách vai được cung cấp (nếu có); cùng một người "
    "luôn giữ cùng một mã trong suốt transcript. S1 thường là người dẫn/phỏng vấn.\n"
    "4. Nếu thực tế chỉ có MỘT người nói (bài giảng, độc thoại), trả về đúng một mốc ở câu 0.\n"
    "5. CHỈ trả về JSON hợp lệ, không giải thích, không rào markdown."
)

_SEGMENT_SCHEMA = (
    '{"boundaries": [{"line": <số nguyên>, "speaker": "S1"}, ...]}'
)

_ROSTER_SYSTEM = (
    "Bạn là chuyên gia nhận diện nhân vật trong video phỏng vấn/hội thoại. "
    "Dựa vào tiêu đề, kênh, mô tả video và trích đoạn lời thoại của từng vai, hãy xác định "
    "TÊN THẬT và GIỚI TÍNH của từng người nói.\n\n"
    "QUY TẮC:\n"
    "1. gender chỉ nhận 'male', 'female', hoặc 'unknown'. Không chắc thì trả 'unknown' — "
    "đoán bừa tệ hơn là thừa nhận không biết. Nếu có ghi chú 'giọng đo được', hãy tin ghi chú đó.\n"
    "2. role nhận 'host' (người dẫn/phỏng vấn) hoặc 'guest' (khách mời).\n"
    "3. confidence là số thực 0.0-1.0.\n"
    "4. Tên thật lấy từ lời tự giới thiệu, cách người khác gọi, tiêu đề hoặc mô tả. Nếu không "
    "xác định được, đặt name là mô tả ngắn tiếng Việt, khác nhau giữa các vai (ví dụ 'Người dẫn', "
    "'Khách mời nữ', 'Trợ lý AI').\n"
    "5. Nếu hai mã rõ ràng là CÙNG MỘT NGƯỜI (cùng tên thật, nhận giọng tách nhầm một người "
    "thành hai), hãy đặt CÙNG một name cho cả hai mã.\n"
    "6. CHỈ trả về JSON hợp lệ, không giải thích, không rào markdown."
)

_ROSTER_SCHEMA = (
    '{"speakers": [{"id": "S1", "name": "...", "gender": "male|female|unknown", '
    '"role": "host|guest", "confidence": 0.0}]}'
)

_CAST_PREVIEW_SYSTEM = (
    "Bạn đọc thông tin một video và đoạn đầu transcript, rồi liệt kê NHỮNG NGƯỜI NÓI "
    "trong video (tối đa 8), theo thứ tự xuất hiện. Không bịa người không có mặt. "
    "CHỈ trả về JSON hợp lệ."
)
_CAST_PREVIEW_SCHEMA = '{"speakers": [{"id": "S1", "name": "...", "role": "host|guest"}]}'
_MAX_PREVIEW_CAST = 8


def _preview_cast(text: str, video_info: dict[str, Any], llm: LLMClient) -> list[tuple[str, str, str]]:
    """Dựng trước danh sách vai [(id, tên, vai trò)] để các cửa sổ phân vai dùng mã ổn định."""
    prompt = (
        f"Tiêu đề video: {video_info.get('title', '')}\n"
        f"Kênh: {video_info.get('channel', '')}\n"
        f"Mô tả: {str(video_info.get('description', ''))[:1500]}\n\n"
        f"Đoạn đầu transcript:\n{re.sub(r'>>+', '', text)[:6000]}\n\n"
        f"Trả về JSON đúng cấu trúc: {_CAST_PREVIEW_SCHEMA}"
    )
    try:
        raw = llm.complete(
            system=_CAST_PREVIEW_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=800,
            json_mode=True,
        )
    except Exception as e:
        print(f"⚠️ [speakers] Không dựng trước được danh sách vai: {e}", file=sys.stderr)
        return []
    data = _parse_json_object(raw) or {}
    cast: list[tuple[str, str, str]] = []
    for i, item in enumerate(data.get("speakers") or [], 1):
        if not isinstance(item, dict) or len(cast) >= _MAX_PREVIEW_CAST:
            continue
        cast.append((f"S{i}", str(item.get("name") or f"S{i}").strip(), str(item.get("role") or "guest")))
    return cast


def _cast_hint(cast: list[tuple[str, str, str]]) -> str:
    if not cast:
        return ""
    lines = "\n".join(f"- {sid} = {name} ({'người dẫn' if role == 'host' else 'khách'})" for sid, name, role in cast)
    return f"Danh sách vai (chỉ dùng các mã này):\n{lines}\n"


def _llm_segment_window(
    sentences: list[str],
    llm: LLMClient,
    offset: int,
    known_speakers: list[str],
    cast_hint: str = "",
    context: list[tuple[str, str]] | None = None,
) -> list[tuple[int, str]]:
    """Hỏi LLM các mốc đổi vai trong một cửa sổ câu. Trả [(chỉ_số_tuyệt_đối, speaker)]."""
    numbered = "\n".join(f"[{i}] {s}" for i, s in enumerate(sentences))
    carry = (
        f"\nCác mã người nói đã dùng ở phần trước (hãy tái sử dụng nếu cùng người): "
        f"{', '.join(known_speakers)}\n" if known_speakers and not cast_hint else "\n"
    )
    tail = ""
    if context:
        tail = "Ngữ cảnh — các câu cuối của phần trước (KHÔNG đánh số, chỉ để giữ mạch):\n" + "\n".join(
            f"({sid}) {sent}" for sid, sent in context
        ) + "\n\n"
    prompt = (
        f"{cast_hint}{tail}"
        f"Transcript đã đánh số câu (từ 0 đến {len(sentences) - 1}):{carry}\n"
        f"{numbered}\n\n"
        f"Trả về JSON đúng cấu trúc: {_SEGMENT_SCHEMA}"
    )

    try:
        raw = llm.complete(
            system=_SEGMENT_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=4000,
        )
    except Exception as e:
        print(f"⚠️ [speakers] LLM phân vai lỗi ở cửa sổ offset={offset}: {e}", file=sys.stderr)
        return []

    data = _parse_json_object(raw)
    if not data or not isinstance(data.get("boundaries"), list):
        print(f"⚠️ [speakers] LLM trả JSON không hợp lệ ở offset={offset}, bỏ qua cửa sổ.", file=sys.stderr)
        return []

    out: list[tuple[int, str]] = []
    for item in data["boundaries"]:
        if not isinstance(item, dict):
            continue
        try:
            line = int(item.get("line"))
        except (TypeError, ValueError):
            continue
        speaker = str(item.get("speaker") or "").strip() or "S1"
        # Kẹp chỉ số vào đúng phạm vi cửa sổ — model đôi khi trả số ngoài dải.
        if 0 <= line < len(sentences):
            out.append((offset + line, speaker))
    return sorted(set(out))


def _turns_from_llm(
    text: str,
    llm: LLMClient,
    cast: list[tuple[str, str, str]] | None = None,
) -> list[tuple[str, str]]:
    """Phân vai bằng LLM, tái dựng TẤT ĐỊNH nên không mất một ký tự nào.

    Có danh sách vai dựng trước thì mọi cửa sổ dùng chung bộ mã đó (mã lạ gom
    về một vai "khác"), kèm vài câu cuối của cửa sổ trước để giữ mạch — tránh
    mỗi cửa sổ tự đặt mã mới (bản Meta Connect cũ ra 19 "người nói").
    """
    sentences = _split_sentences(text)
    if len(sentences) < 4:
        return []

    # Chia cửa sổ theo ký tự, cắt ở ranh giới câu
    windows: list[tuple[int, list[str]]] = []
    current: list[str] = []
    current_len = 0
    start_idx = 0
    for idx, sent in enumerate(sentences):
        if current and current_len + len(sent) > _WINDOW_CHARS:
            windows.append((start_idx, current))
            current, current_len, start_idx = [], 0, idx
        current.append(sent)
        current_len += len(sent)
    if current:
        windows.append((start_idx, current))

    cast = cast or []
    allowed = {sid for sid, _, _ in cast}
    other = f"S{len(cast) + 1}"
    hint = _cast_hint(cast)

    boundaries: list[tuple[int, str]] = []
    known: list[str] = []
    for w_idx, (offset, window) in enumerate(windows, 1):
        print(f"   🗣️ [speakers] Phân vai cửa sổ {w_idx}/{len(windows)} ({len(window)} câu)...")
        context = None
        if boundaries and offset >= 3:
            def _speaker_at(i: int) -> str:
                return next((sp for ln, sp in reversed(boundaries) if ln <= i), "S1")
            context = [(_speaker_at(i), sentences[i]) for i in range(offset - 3, offset)]
        found = _llm_segment_window(window, llm, offset, known, cast_hint=hint, context=context)
        if allowed:
            found = [(ln, sp if sp in allowed else other) for ln, sp in found]
        for _, speaker in found:
            if speaker not in known:
                known.append(speaker)
        boundaries.extend(found)

    if not boundaries:
        return []

    boundaries = sorted(set(boundaries))
    # Luôn có mốc ở câu 0 để không đánh rơi phần đầu.
    if boundaries[0][0] != 0:
        boundaries.insert(0, (0, boundaries[0][1]))

    turns: list[tuple[str, str]] = []
    for i, (line, speaker) in enumerate(boundaries):
        end = boundaries[i + 1][0] if i + 1 < len(boundaries) else len(sentences)
        body = " ".join(sentences[line:end]).strip()
        if body:
            turns.append((speaker, body))
    return turns


# ── Nhánh markers: ranh giới từ ">>", danh tính do LLM gán ──

_MARKER_WINDOW = 60

_MARKER_SYSTEM = (
    "Bạn phân vai cho transcript hội thoại. Transcript đã được tách sẵn thành các lượt nói "
    "(ranh giới CHẮC CHẮN đúng: mỗi lượt là một lần đổi người nói). Nhiệm vụ: cho biết MỖI lượt "
    "do ai nói, bằng mã trong danh sách vai.\n"
    "- Hai lượt liền nhau thường là hai người khác nhau, nhưng KHÔNG bắt buộc luân phiên "
    "(có thể có 3 người trở lên, hoặc một người bị ngắt quãng).\n"
    "- Dựa vào nội dung: ai hỏi, ai trả lời, ai được gọi tên, ai kể chuyện của mình.\n"
    "- CHỈ trả về JSON hợp lệ."
)


def _marker_chunks(text: str) -> list[str]:
    chunks = [c.strip() for c in re.split(r"\s*>>+\s*", text) if c.strip()]
    return chunks if len(chunks) >= _MIN_TURNS_FOR_MULTI else []


def _assign_marker_speakers(
    chunks: list[str],
    llm: LLMClient,
    cast: list[tuple[str, str, str]],
) -> list[str] | None:
    """Gán danh tính cho từng đoạn giữa các marker ">>"; None nếu LLM không dùng được."""
    if len(cast) < 2:
        cast = [("S1", "Người dẫn", "host"), ("S2", "Khách mời", "guest")]
    allowed = [sid for sid, _, _ in cast]
    hint = _cast_hint(cast)
    labels: list[str] = []

    def _excerpt(chunk: str) -> str:
        return chunk if len(chunk) <= 260 else f"{chunk[:180]} … {chunk[-70:]}"

    for w0 in range(0, len(chunks), _MARKER_WINDOW):
        window = chunks[w0:w0 + _MARKER_WINDOW]
        context = ""
        if labels:
            prev = range(max(0, w0 - 3), w0)
            context = "Các lượt ngay trước (đã gán, chỉ để giữ mạch):\n" + "\n".join(
                f"({labels[i]}) {_excerpt(chunks[i])}" for i in prev
            ) + "\n\n"
        numbered = "\n".join(f"[{i}] {_excerpt(c)}" for i, c in enumerate(window))
        prompt = (
            f"{hint}\n{context}Các lượt cần gán (từ 0 đến {len(window) - 1}):\n{numbered}\n\n"
            f'Trả về JSON: {{"speakers": ["S1", "S2", ...]}} — đúng {len(window)} phần tử, theo thứ tự.'
        )
        got: list[str] | None = None
        try:
            raw = llm.complete(
                system=_MARKER_SYSTEM,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=1500,
                json_mode=True,
            )
            data = _parse_json_object(raw) or {}
            cand = [str(x).strip() for x in data.get("speakers") or []]
            if len(cand) == len(window) and all(c in allowed for c in cand):
                got = cand
        except Exception as e:
            print(f"⚠️ [speakers] LLM gán vai theo marker lỗi: {e}", file=sys.stderr)
        if got is None:
            if not labels and w0 == 0:
                return None
            # Hỏng một cửa sổ: luân phiên tiếp nối để không phá phần đã gán đúng.
            last = labels[-1] if labels else allowed[1]
            other = allowed[0] if last != allowed[0] else allowed[1]
            got = [other if i % 2 == 0 else last for i in range(len(window))]
        labels.extend(got)
    return labels


# ── Đặt tên + suy giới tính cho từng vai ──

_SELF_INTRO_RE = re.compile(
    r"[^.?!]*\b(?:I'm|I am|my name is|this is|call me|tôi là|mình là)\s+[A-ZÀ-Ỹ][^.?!]{0,60}[.?!]?",
    re.IGNORECASE,
)


def _speaker_sample(turns: list[tuple[str, str]], sid: str, limit: int = 900) -> str:
    """Trích đoạn đại diện của một vai: 3 lượt đầu + các câu tự giới thiệu."""
    own = [t for s, t in turns if s == sid]
    parts = [t[:300] for t in own[:3]]
    intros = [m.group(0).strip() for t in own for m in _SELF_INTRO_RE.finditer(t)][:3]
    parts += [f"(tự giới thiệu) {x}" for x in intros if x not in " ".join(parts)]
    return " … ".join(parts)[:limit]


def _build_roster(
    turns: list[tuple[str, str]],
    video_info: dict[str, Any],
    llm: LLMClient,
    known_names: dict[str, str] | None = None,
    talk_share: dict[str, float] | None = None,
    measured_genders: dict[str, str] | None = None,
) -> list[Speaker]:
    """Hỏi LLM tên thật + giới tính cho từng mã người nói.

    known_names (id → tên hiển thị) dùng khi script gốc đã có nhãn tên tường
    minh (nhánh name_labels): tên đó ĐÁNG TIN hơn suy đoán của LLM nên luôn
    thắng, LLM chỉ còn việc suy giới tính + vai trò. measured_genders (đo từ cao
    độ giọng) cũng thắng giới tính LLM đoán.
    """
    known_names = known_names or {}
    talk_share = talk_share or {}
    measured_genders = {k: v for k, v in (measured_genders or {}).items() if v in ("male", "female")}
    ids: list[str] = []
    for speaker_id, _ in turns:
        if speaker_id not in ids:
            ids.append(speaker_id)

    samples = []
    for sid in ids:
        notes = []
        if sid in talk_share:
            notes.append(f"nói {talk_share[sid]:.0%} thời lượng")
        if sid in measured_genders:
            notes.append(f"giọng đo được: {'nam' if measured_genders[sid] == 'male' else 'nữ'}")
        header = f"--- {sid}" + (f" ({', '.join(notes)})" if notes else "") + " ---"
        samples.append(f"{header}\n{_speaker_sample(turns, sid)}")

    prompt = (
        f"Tiêu đề video: {video_info.get('title', '')}\n"
        f"Kênh: {video_info.get('channel', '')}\n"
        f"Mô tả: {str(video_info.get('description', ''))[:1500]}\n\n"
        f"Trích đoạn lời thoại của từng người nói:\n\n"
        + "\n\n".join(samples)
        + f"\n\nTrả về JSON đúng cấu trúc: {_ROSTER_SCHEMA}"
    )

    fallback = [
        Speaker(id=sid, name=known_names.get(sid, sid), gender=measured_genders.get(sid, "unknown"), role="guest")
        for sid in ids
    ]
    try:
        raw = llm.complete(
            system=_ROSTER_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=2000,
            json_mode=True,
        )
    except Exception as e:
        print(f"⚠️ [speakers] Không nhận diện được tên/giới tính: {e}", file=sys.stderr)
        return fallback

    data = _parse_json_object(raw)
    if not data or not isinstance(data.get("speakers"), list):
        print("⚠️ [speakers] LLM trả roster không hợp lệ, dùng mã mặc định.", file=sys.stderr)
        return fallback

    parsed: dict[str, Speaker] = {}
    for item in data["speakers"]:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id") or "").strip()
        if sid not in ids:
            continue
        role = str(item.get("role") or "guest").strip().lower()
        if role not in ("host", "guest"):
            role = "host" if any(h in role for h in _HOST_HINTS) else "guest"
        try:
            conf = float(item.get("confidence", 0.0))
        except (TypeError, ValueError):
            conf = 0.0
        parsed[sid] = Speaker(
            id=sid,
            # Tên trong script gốc (nếu có) luôn thắng suy đoán của LLM.
            name=known_names.get(sid) or str(item.get("name") or sid).strip() or sid,
            gender=measured_genders.get(sid) or _normalize_gender(item.get("gender")),
            role=role,
            confidence=max(0.0, min(1.0, conf)),
        )

    return [
        parsed.get(sid, Speaker(id=sid, name=known_names.get(sid, sid), gender=measured_genders.get(sid, "unknown")))
        for sid in ids
    ]


def _name_key(name: str) -> str:
    """Khoá so sánh tên: bỏ dấu, hạ chữ thường, bỏ ký tự không phải chữ/số."""
    folded = unicodedata.normalize("NFKD", name or "").replace("đ", "d").replace("Đ", "D")
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w]+", " ", folded.lower()).split())


def _merge_same_name_speakers(
    speakers: list[Speaker],
    turns: list[tuple[str, str]],
    turn_times: list[float],
    talk_share: dict[str, float],
    measured: dict[str, str],
) -> tuple[list[Speaker], list[tuple[str, str]], list[float], dict[str, float], dict[str, str]]:
    """Gộp các mã người nói mà LLM đặt cùng một tên thật (nhận giọng tách nhầm một người).

    Nhận giọng từ audio có thể chia một người thành nhiều cụm; LLM nhận ra họ cùng
    tên nhưng nếu giữ nguyên thì bot hiện 2 vai và cấp 2 giọng đọc cho một người.
    Vai đại diện là vai nói nhiều nhất. Không gộp khi cả hai vai đều có giới tính ĐO
    từ giọng mà khác nhau — khi đó trùng tên chỉ là nhãn chung chung cho 2 người khác nhau.
    """
    by_key: dict[str, list[Speaker]] = {}
    for sp in speakers:
        key = _name_key(sp.name)
        if key and key != _name_key(sp.id):
            by_key.setdefault(key, []).append(sp)

    remap: dict[str, str] = {}
    for group in by_key.values():
        if len(group) < 2:
            continue
        group = sorted(group, key=lambda s: -talk_share.get(s.id, 0.0))
        keeper = group[0]
        for other in group[1:]:
            a, b = measured.get(keeper.id), measured.get(other.id)
            if a and b and a != b:
                continue
            remap[other.id] = keeper.id
    if not remap:
        return speakers, turns, turn_times, talk_share, measured

    merged_turns: list[tuple[str, str]] = []
    merged_times: list[float] = []
    for i, (sid, text) in enumerate(turns):
        sid = remap.get(sid, sid)
        if merged_turns and merged_turns[-1][0] == sid:
            merged_turns[-1] = (sid, f"{merged_turns[-1][1]} {text}".strip())
        else:
            merged_turns.append((sid, text))
            if turn_times:
                merged_times.append(turn_times[i])

    new_share = dict(talk_share)
    new_measured = dict(measured)
    new_speakers = list(speakers)
    for gone, keep_id in remap.items():
        keeper = next(s for s in new_speakers if s.id == keep_id)
        dup = next(s for s in new_speakers if s.id == gone)
        if dup.role == "host":
            keeper.role = "host"
        keeper.confidence = max(keeper.confidence, dup.confidence)
        if keeper.gender not in ("male", "female") and dup.gender in ("male", "female"):
            keeper.gender = dup.gender
        if gone in new_share:
            new_share[keep_id] = new_share.get(keep_id, 0.0) + new_share.pop(gone)
        if gone in new_measured and keep_id not in new_measured:
            new_measured[keep_id] = new_measured[gone]
        new_measured.pop(gone, None)
        new_speakers = [s for s in new_speakers if s.id != gone]

    print(
        "   🧩 [speakers] Gộp vai trùng tên: "
        + ", ".join(f"{gone}→{keep}" for gone, keep in remap.items())
    )
    return new_speakers, merged_turns, merged_times, new_share, new_measured


# ── API chính ──

def detect_speakers(
    text: str,
    video_info: dict[str, Any] | None = None,
    llm: LLMClient | None = None,
    use_llm: bool = True,
    use_llm_segmentation: bool | None = None,
    cues: list[Cue] | None = None,
    diarization: Any = None,
    drop_backchannel: bool = True,
) -> SpeakerPlan:
    """Phân tích transcript thành các lượt nói kèm vai và giới tính.

    Bảo đảm KHÔNG MẤT CHỮ Ở PHẦN NỘI DUNG: tổng ký tự của các turn cộng với
    ký tự nhãn tên đã chủ động lược bỏ (nhánh name_labels) luôn bằng transcript
    gốc. Nếu phát hiện lệch ngoài dự tính, hàm tự quay về chế độ một người nói.
    Ngoại lệ có chủ đích duy nhất là bỏ câu đệm ("Yeah.") SAU khi đã kiểm tra.

    Args:
        text: Transcript (có thể chứa marker ">>" do youtube.py giữ lại, hoặc
            nhãn "Tên: nội dung" ở đầu mỗi lượt do người dùng tự soạn).
        video_info: Dict metadata video (title, channel, description...).
        llm: LLMClient dùng lại; None thì tự tạo.
        use_llm: Tắt để không gọi LLM (kể cả đặt tên/giới tính) — test nhanh,
            không tốn token.
        use_llm_segmentation: Cho phép hỏi LLM tìm chỗ đổi vai / gán vai theo
            marker khi KHÔNG có nhận giọng từ audio. Mặc định theo `use_llm`;
            đặt False để chỉ chấp nhận multi-speaker khi có tín hiệu cấu trúc
            rẻ tiền (nhãn tên / marker ">>") — tránh gọi LLM dò mù trên văn bản
            độc thoại bình thường (vd. sách/bài viết đưa vào chế độ Podcast
            Chuyên Sâu) trong khi vẫn giữ nguyên khả năng suy giới tính qua LLM.
        cues: Transcript có mốc thời gian (youtube.py) — cần cho nhánh audio.
        diarization: Kết quả `diarization.diarize_video()`; có cùng `cues` thì
            phân vai theo GIỌNG THẬT thay vì đoán từ chữ.
        drop_backchannel: Bỏ lượt chỉ có từ đệm kẹp giữa hai lượt cùng người.
    """
    if use_llm_segmentation is None:
        use_llm_segmentation = use_llm
    video_info = video_info or {}
    text = (text or "").strip()
    if not text:
        return SpeakerPlan()

    def _single() -> SpeakerPlan:
        body = re.sub(r"\s*>>+\s*", " ", text).strip()
        return SpeakerPlan(
            speakers=[Speaker(id="S1", name="Người dẫn", gender="unknown", role="host", confidence=1.0)],
            turns=[("S1", body)],
            source="single",
            talk_share={"S1": 1.0},
        )

    stripped_chars = 0
    known_names: dict[str, str] = {}
    turn_times: list[float] = []
    aligned: AlignedTurns | None = None
    cast: list[tuple[str, str, str]] = []

    def _llm() -> LLMClient:
        nonlocal llm
        if llm is None:
            llm = LLMClient()
        return llm

    # Nhánh 0 — script gốc đã có nhãn "Tên: nội dung", tín hiệu rẻ và chắc nhất
    turns, stripped_chars, known_names = _turns_from_name_labels(text)
    source = "name_labels"

    # Nhánh audio — nhận giọng thật từ audio, ghép với transcript có mốc thời gian
    if not turns and cues and diarization is not None and getattr(diarization, "segments", None):
        f0_between = diarization.f0_between if getattr(diarization, "pitch_track", None) else None
        aligned = turns_from_diarization(cues, diarization.segments, f0_between)
        if aligned and aligned.turns:
            single_by_audio = len({sid for sid, _ in aligned.turns}) < 2
            # Audio chỉ nghe ra 1 giọng nhưng phụ đề có marker đổi lượt → tin marker hơn.
            if not (single_by_audio and len(_marker_chunks(text)) >= 3):
                turns, turn_times, source = aligned.turns, aligned.turn_times, "audio"
            else:
                aligned = None
        else:
            aligned = None

    # Nhánh 1 — marker ">>": ranh giới chắc chắn; danh tính do LLM gán (hoặc luân phiên)
    if not turns:
        chunks = _marker_chunks(text)
        if chunks:
            source = "markers"
            ids = None
            if use_llm_segmentation:
                cast = _preview_cast(text, video_info, _llm())
                ids = _assign_marker_speakers(chunks, _llm(), cast)
            turns = list(zip(ids, chunks)) if ids else _turns_from_markers(text)

    # Nhánh 2 — không có marker/nhãn thì hỏi LLM dò mù (tốn kém, có thể tắt riêng)
    if not turns and use_llm_segmentation:
        cast = cast or _preview_cast(text, video_info, _llm())
        turns = _turns_from_llm(text, _llm(), cast)
        source = "llm"

    if source != "audio":
        turns = _merge_adjacent(turns)
    if len(turns) < _MIN_TURNS_FOR_MULTI:
        return _single()

    # Kiểm tra bất biến "không mất chữ" trước khi chấp nhận kết quả — cộng bù
    # phần nhãn tên đã chủ động lược bỏ (không phải nội dung bị mất).
    def _norm(s: str) -> str:
        return re.sub(r"\s+", "", re.sub(r">>+", "", s))

    original_chars = len(_norm(text))
    turn_chars = len(_norm(" ".join(t for _, t in turns))) + stripped_chars
    if turn_chars != original_chars:
        delta = original_chars - turn_chars
        print(
            f"⚠️ [speakers] Phân vai làm lệch {delta} ký tự so với bản gốc "
            f"({turn_chars} vs {original_chars}). Quay về chế độ một người nói để "
            f"đảm bảo không mất nội dung.",
            file=sys.stderr,
        )
        return _single()

    dropped = 0
    if drop_backchannel and source != "name_labels":
        turns, turn_times, dropped = drop_backchannels(turns, turn_times)
        if dropped:
            print(f"   🤫 [speakers] Bỏ {dropped} câu đệm ngắn chen giữa lượt của người khác.")
        if len({sid for sid, _ in turns}) < _MIN_TURNS_FOR_MULTI:
            return _single()

    talk_share = aligned.talk_share if aligned else _talk_share_by_chars(turns)
    measured = dict(aligned.genders) if aligned else {}

    # Đặt tên + suy giới tính
    if use_llm:
        speakers = _build_roster(
            turns, video_info, _llm(), known_names=known_names,
            talk_share=talk_share, measured_genders=measured,
        )
    else:
        speakers = [
            Speaker(id=sid, name=known_names.get(sid, sid), gender=measured.get(sid, "unknown"))
            for sid in dict.fromkeys(s for s, _ in turns)
        ]

    # Một người bị nhận giọng tách làm nhiều cụm (cùng tên) → gộp lại thành một vai
    speakers, turns, turn_times, talk_share, measured = _merge_same_name_speakers(
        speakers, turns, turn_times, talk_share, measured,
    )
    if len(speakers) < _MIN_TURNS_FOR_MULTI or len({sid for sid, _ in turns}) < _MIN_TURNS_FOR_MULTI:
        return _single()

    # Người nói đầu tiên mặc định là host nếu LLM không chỉ ra ai cả
    if speakers and not any(s.role == "host" for s in speakers):
        speakers[0].role = "host"

    plan = SpeakerPlan(
        speakers=speakers,
        turns=turns,
        source=source,
        turn_times=turn_times,
        talk_share=talk_share,
        voice_measured={sid for sid, g in measured.items() if g in ("male", "female")},
        dropped_backchannels=dropped,
    )
    print(
        f"🗣️ [speakers] Nhận diện {len(speakers)} người nói qua '{source}': "
        + ", ".join(
            f"{s.id}={s.display} ({s.gender}, {s.role}, {talk_share.get(s.id, 0):.0%})" for s in speakers
        )
        + f" · {len(turns)} lượt nói"
    )
    return plan


def video_info_for(article: Any) -> dict[str, Any]:
    """Metadata video cho LLM đặt tên vai / viết phản biện (kèm mô tả video)."""
    return {
        "title": getattr(article, "video_title", "") or getattr(article, "title", ""),
        "channel": getattr(article, "author", ""),
        "description": getattr(article, "description", "") or "",
    }


def detect_video_speakers(
    article: Any,
    llm: LLMClient | None = None,
    use_audio: bool = True,
) -> SpeakerPlan:
    """Phân vai cho một video YouTube: tải audio → nhận giọng → ghép transcript → đặt tên.

    Dùng chung cho bot Telegram và scripts/make_yt_full_podcast.py. Nhận giọng
    lỗi hoặc bị tắt (HEARO_DIARIZATION=off) thì tự quay về phân vai từ chữ.
    """
    diar = None
    cues = getattr(article, "cues", None) or []
    video_id = getattr(article, "video_id", "")
    if use_audio and cues and video_id:
        from ebook_translator.core.diarization import diarize_video

        diar = diarize_video(article.url, video_id, getattr(article, "time_ranges", None))
    return detect_speakers(article.text, video_info_for(article), llm=llm, cues=cues, diarization=diar)
