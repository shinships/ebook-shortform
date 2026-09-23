"""Regression tests cho ebook_translator.core.speakers.detect_speakers().

Bug đã sửa (2026-09-23): _turns_from_name_labels() đếm `len(label) + 1` ký tự
đã lược bỏ, nhưng bất biến "không mất chữ" trong detect_speakers() so sánh
trên bản ĐÃ STRIP TOÀN BỘ WHITESPACE (kể cả whitespace NỘI BỘ trong nhãn tên,
xem `_norm()`). Với nhãn tên có khoảng trắng bên trong (vd. "Andrew Huberman",
"Fei-Fei Li") — tức gần như MỌI tên người thật — `stripped_chars` bị đếm dư
đúng bằng số khoảng trắng trong nhãn, khiến turn_chars > original_chars và
bất biến luôn false-fail. Hậu quả: detect_speakers() ÂM THẦM quay về chế độ
một người nói (SpeakerPlan.source == "single") ngay cả khi script gốc là hội
thoại 2 vai hợp lệ — MỘT giọng đọc toàn bộ cả hai nhân vật (kèm nguyên nhãn
tên chưa gỡ), thay vì mỗi giọng chỉ đọc đúng lời của nhân vật mình, đúng thứ
tự. Root cause: src/ebook_translator/core/speakers.py, hàm
_turns_from_name_labels(), dòng `stripped_chars += len(label) + 1`.

Các test dưới đây chạy OFFLINE (use_llm=False, use_llm_segmentation=False) —
không gọi LLM/mạng — và bao phủ: hội thoại luân phiên, lượt liên tiếp cùng
người nói, và nhãn không hợp lệ (không phải tên nhân vật thật).
"""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# speakers.py import LLMClient ở top-level (dùng khi use_llm=True); các test này
# gọi detect_speakers với use_llm=False nên không cần mạng, nhưng vẫn cần
# httpx import được — stub nhẹ nếu môi trường thiếu, giống test_tts_cast_resolution.py.
try:
    import httpx  # noqa: F401
except ModuleNotFoundError:
    httpx_stub = types.ModuleType("httpx")

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

    httpx_stub.Client = _FakeClient
    httpx_stub.Timeout = lambda *a, **k: None
    sys.modules["httpx"] = httpx_stub

from ebook_translator.core.speakers import detect_speakers


def turns_only(plan):
    return [(sid, text) for sid, text in plan.turns]


class NameLabelAlternatingTests(unittest.TestCase):
    """Hội thoại luân phiên đều đặn A/B/A/B... với tên có khoảng trắng nội bộ."""

    def test_two_speakers_with_multiword_names_are_kept_multi(self) -> None:
        text = (
            "Andrew Huberman: Chao mung ban den voi podcast hom nay.\n\n"
            "Fei-Fei Li: Cam on Andrew da moi toi tham gia chuong trinh.\n\n"
            "Andrew Huberman: Toi rat vui duoc noi chuyen voi ban ve AI.\n\n"
            "Fei-Fei Li: Dung vay, day la chu de rat thu vi.\n\n"
            "Andrew Huberman: Hen gap lai cac ban trong tap sau nhe.\n"
        )
        plan = detect_speakers(text, use_llm=False, use_llm_segmentation=False)

        # Trước fix: source=="single" (bug), toàn bộ text gộp vào 1 turn kèm nhãn.
        self.assertEqual(plan.source, "name_labels")
        self.assertTrue(plan.is_multi)
        self.assertEqual({s.id for s in plan.speakers}, {"S1", "S2"})

        turns = turns_only(plan)
        self.assertEqual(len(turns), 5)
        # Mỗi giọng chỉ đọc đúng lời của nhân vật mình, đúng thứ tự luân phiên.
        self.assertEqual([sid for sid, _ in turns], ["S1", "S2", "S1", "S2", "S1"])
        self.assertEqual(
            turns[0][1].strip(), "Chao mung ban den voi podcast hom nay."
        )
        self.assertEqual(
            turns[1][1].strip(),
            "Cam on Andrew da moi toi tham gia chuong trinh.",
        )
        # Nhãn tên phải được gỡ khỏi nội dung đọc (không rò rỉ "Fei-Fei Li:" vào TTS).
        for _, body in turns:
            self.assertNotIn(":", body[:20])

    def test_single_word_names_were_never_affected_by_the_bug(self) -> None:
        """Hồi quy: tên 1 từ (không khoảng trắng) đã đúng từ trước, không được vỡ."""
        text = (
            "Host: Chao mung ban den voi podcast.\n\n"
            "Guest: Cam on ban da moi toi.\n\n"
            "Host: Vay hay bat dau nhe.\n"
        )
        plan = detect_speakers(text, use_llm=False, use_llm_segmentation=False)
        self.assertEqual(plan.source, "name_labels")
        self.assertEqual(
            [sid for sid, _ in plan.turns], ["S1", "S2", "S1"]
        )


class NameLabelConsecutiveSameSpeakerTests(unittest.TestCase):
    """Nhiều lượt liên tiếp của CÙNG một người nói phải được gộp đúng, không lẫn giọng."""

    def test_consecutive_turns_from_same_multiword_speaker_are_merged(self) -> None:
        text = (
            "Chris Williamson: Chao mung tro lai voi chuong trinh cua toi.\n\n"
            "Chris Williamson: Hom nay chung ta co mot khach moi dac biet.\n\n"
            "Andrew Huberman: Cam on Chris, toi rat vui duoc o day.\n\n"
            "Andrew Huberman: Hay bat dau voi cau hoi dau tien nhe.\n\n"
            "Andrew Huberman: Toi nghi day la chu de quan trong.\n\n"
            "Chris Williamson: Dong y, hay di sau vao no.\n"
        )
        plan = detect_speakers(text, use_llm=False, use_llm_segmentation=False)
        self.assertEqual(plan.source, "name_labels")
        self.assertTrue(plan.is_multi)

        turns = turns_only(plan)
        # 3 lượt liên tiếp của Andrew Huberman phải gộp thành 1 turn duy nhất,
        # không được tách xen kẽ nhầm sang giọng Chris Williamson.
        self.assertEqual(len(turns), 3)
        ids = [sid for sid, _ in turns]
        self.assertEqual(ids, ["S1", "S2", "S1"])
        self.assertEqual(ids.count(ids[1]), 1)
        # Turn giữa (Andrew Huberman) phải chứa đủ cả 3 câu gốc, đúng thứ tự.
        self.assertIn("cau hoi dau tien", turns[1][1])
        self.assertIn("chu de quan trong", turns[1][1])
        self.assertTrue(
            turns[1][1].index("cau hoi dau tien")
            < turns[1][1].index("chu de quan trong")
        )
        # Turn đầu (Chris) và turn cuối (Chris) là hai speaker id khác turn giữa.
        self.assertNotEqual(turns[0][0], turns[1][0])
        self.assertNotEqual(turns[1][0], turns[2][0])
        self.assertEqual(turns[0][0], turns[2][0])


class NameLabelInvalidLabelTests(unittest.TestCase):
    """Nhãn không phải tên nhân vật thật không được ép thành hội thoại giả."""

    def test_generic_colon_headers_never_lose_or_duplicate_content(self) -> None:
        """Nhãn dạng "Tiêu đề: nội dung" (không phải tên nhân vật thật) là giới
        hạn heuristic đã biết — module không thể phân biệt ngữ nghĩa "Chapter 1:"
        với một tên nhân vật thật. Bất kể tách vai (multi) hay gộp về single,
        điều BẮT BUỘC không được vi phạm là bất biến không mất/không thêm chữ:
        mọi đoạn nội dung gốc phải còn nguyên vẹn, đúng thứ tự, không lặp.
        """
        text = (
            "Introduction: This is not really a speaker.\n\n"
            "Chapter 1: Neither is this.\n\n"
            "Random note: More non-dialogue text here to pad it out.\n"
        )
        plan = detect_speakers(text, use_llm=False, use_llm_segmentation=False)
        joined = " ".join(t for _, t in plan.turns)
        fragments = [
            "This is not really a speaker.",
            "Neither is this.",
            "More non-dialogue text here to pad it out.",
        ]
        last_pos = -1
        for fragment in fragments:
            pos = joined.find(fragment)
            self.assertNotEqual(pos, -1, f"missing fragment: {fragment!r}")
            self.assertGreater(pos, last_pos, f"out of order: {fragment!r}")
            last_pos = pos

    def test_too_few_labeled_turns_falls_back_to_single(self) -> None:
        """Chỉ 1 nhãn hợp lệ (dưới _MIN_LABELED_TURNS) -> không tách vai."""
        text = "Alice Johnson: Xin chao, day chi la mot doan van thuong."
        plan = detect_speakers(text, use_llm=False, use_llm_segmentation=False)
        self.assertFalse(plan.is_multi)


class MarkerBasedTurnRoutingTests(unittest.TestCase):
    """Nhánh phụ đề có marker '>>' (không có nhãn tên) — kiểm tra không mất chữ."""

    def test_marker_alternation_preserves_order_and_content(self) -> None:
        text = (
            ">> Xin chao va chao mung den voi chuong trinh cua chung toi hom nay. "
            ">> Cam on da moi toi, toi rat vui duoc o day. "
            ">> Hay ke cho khan gia nghe ve du an moi cua ban. "
            ">> Chac chan roi, day la mot du an rat thu vi."
        )
        plan = detect_speakers(text, use_llm=False, use_llm_segmentation=False)
        self.assertEqual(plan.source, "markers")
        self.assertTrue(plan.is_multi)
        turns = turns_only(plan)
        self.assertEqual([sid for sid, _ in turns], ["S1", "S2", "S1", "S2"])
        # Không mất một câu nào, đúng thứ tự xuất hiện gốc.
        self.assertIn("chao mung", turns[0][1])
        self.assertIn("Cam on", turns[1][1])
        self.assertIn("du an moi", turns[2][1])
        self.assertIn("rat thu vi", turns[3][1])


if __name__ == "__main__":
    unittest.main()
