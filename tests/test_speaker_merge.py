"""Regression tests cho việc gộp vai trùng tên trong ebook_translator.core.speakers.

Bug: nhận giọng từ audio tách MỘT người thành nhiều cụm (S1, S3 cùng là Annie Duke);
LLM đặt cùng tên cho cả hai nhưng không có bước gộp, nên màn xác nhận dàn giọng hiện
2 nút "Annie Duke" và cấp 2 giọng đọc khác nhau cho một người.

Chạy OFFLINE: LLM được thay bằng fake trả roster JSON dựng sẵn.
"""

from __future__ import annotations

import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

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

from ebook_translator.core import speakers as sp
from ebook_translator.core.speakers import Speaker, _merge_same_name_speakers, detect_speakers


def _roster(*items) -> str:
    return json.dumps({"speakers": [
        {"id": i, "name": n, "gender": g, "role": r, "confidence": 0.9} for i, n, g, r in items
    ]})


class FakeLLM:
    def __init__(self, reply: str) -> None:
        self.reply = reply

    def complete(self, **_kwargs) -> str:
        return self.reply


def _norm_len(turns) -> int:
    return len("".join(t for _, t in turns).replace(" ", ""))


class MergeHelperTests(unittest.TestCase):
    def _three(self):
        speakers = [
            Speaker(id="S1", name="Annie Duke", gender="female", role="guest"),
            Speaker(id="S2", name="Mark Manson", gender="male", role="host"),
            Speaker(id="S3", name="annie  duke", gender="female", role="guest"),
        ]
        turns = [("S1", "aaa"), ("S2", "bbb"), ("S3", "ccc"), ("S3", "ddd"), ("S2", "eee")]
        times = [0.0, 1.0, 2.0, 3.0, 4.0]
        share = {"S1": 0.2, "S2": 0.5, "S3": 0.3}
        return speakers, turns, times, share

    def test_same_name_collapses_to_biggest_speaker(self) -> None:
        speakers, turns, times, share = self._three()
        out_sp, out_turns, out_times, out_share, _ = _merge_same_name_speakers(
            speakers, turns, times, share, {}
        )
        self.assertEqual(sorted(s.id for s in out_sp), ["S2", "S3"])  # S3 nói nhiều hơn S1
        self.assertNotIn("S1", {sid for sid, _ in out_turns})
        self.assertAlmostEqual(out_share["S3"], 0.5)
        self.assertNotIn("S1", out_share)

    def test_adjacent_turns_are_joined_and_times_stay_aligned(self) -> None:
        speakers, turns, times, share = self._three()
        _, out_turns, out_times, _, _ = _merge_same_name_speakers(speakers, turns, times, share, {})
        self.assertEqual(out_turns, [("S3", "aaa"), ("S2", "bbb"), ("S3", "ccc ddd"), ("S2", "eee")])
        self.assertEqual(out_times, [0.0, 1.0, 2.0, 4.0])
        self.assertEqual(len(out_turns), len(out_times))
        self.assertEqual(_norm_len(out_turns), _norm_len(turns))

    def test_no_times_stays_empty(self) -> None:
        speakers, turns, _, share = self._three()
        _, _, out_times, _, _ = _merge_same_name_speakers(speakers, turns, [], share, {})
        self.assertEqual(out_times, [])

    def test_host_role_and_measured_gender_carry_over(self) -> None:
        speakers, turns, times, share = self._three()
        speakers[0].role = "host"
        out_sp, _, _, _, measured = _merge_same_name_speakers(
            speakers, turns, times, share, {"S1": "female"}
        )
        keeper = next(s for s in out_sp if s.id == "S3")
        self.assertEqual(keeper.role, "host")
        self.assertEqual(measured, {"S3": "female"})

    def test_conflicting_measured_genders_are_not_merged(self) -> None:
        speakers = [
            Speaker(id="S1", name="Khách mời", gender="male"),
            Speaker(id="S2", name="Khách mời", gender="female"),
        ]
        turns = [("S1", "a"), ("S2", "b")]
        out_sp, out_turns, *_ = _merge_same_name_speakers(
            speakers, turns, [], {"S1": 0.5, "S2": 0.5}, {"S1": "male", "S2": "female"}
        )
        self.assertEqual(len(out_sp), 2)
        self.assertEqual(out_turns, turns)

    def test_fallback_names_equal_to_ids_are_never_merged(self) -> None:
        speakers = [Speaker(id="S1", name="S1"), Speaker(id="S2", name="S2")]
        out_sp, *_ = _merge_same_name_speakers(speakers, [("S1", "a"), ("S2", "b")], [], {}, {})
        self.assertEqual(len(out_sp), 2)

    def test_vietnamese_accents_fold(self) -> None:
        speakers = [Speaker(id="S1", name="Nguyễn Đức"), Speaker(id="S2", name="nguyen duc"),
                    Speaker(id="S3", name="Khác")]
        out_sp, *_ = _merge_same_name_speakers(
            speakers, [("S1", "a"), ("S3", "b"), ("S2", "c")], [], {"S1": 0.4, "S2": 0.3, "S3": 0.3}, {}
        )
        self.assertEqual(len(out_sp), 2)


class DetectSpeakersMergeTests(unittest.TestCase):
    def test_duplicate_names_from_llm_become_one_speaker(self) -> None:
        text = ">> aaa aaa >> bbb bbb >> ccc ccc >> ddd ddd"
        fake_turns = [("S1", "aaa aaa"), ("S2", "bbb bbb"), ("S3", "ccc ccc"), ("S2", "ddd ddd")]
        llm = FakeLLM(_roster(
            ("S1", "Annie Duke", "female", "guest"),
            ("S2", "Mark Manson", "male", "host"),
            ("S3", "Annie Duke", "female", "guest"),
        ))
        with mock.patch.object(sp, "_turns_from_markers", return_value=fake_turns):
            plan = detect_speakers(text, llm=llm, use_llm=True, use_llm_segmentation=False)

        names = [s.name for s in plan.speakers]
        self.assertEqual(sorted(names), ["Annie Duke", "Mark Manson"])
        self.assertEqual(len({sid for sid, _ in plan.turns}), 2)
        self.assertEqual(plan.source, "markers")

    def test_all_same_name_falls_back_to_single(self) -> None:
        text = ">> aaa aaa >> bbb bbb"
        fake_turns = [("S1", "aaa aaa"), ("S2", "bbb bbb")]
        llm = FakeLLM(_roster(
            ("S1", "Annie Duke", "female", "host"),
            ("S2", "Annie Duke", "female", "guest"),
        ))
        with mock.patch.object(sp, "_turns_from_markers", return_value=fake_turns):
            plan = detect_speakers(text, llm=llm, use_llm=True, use_llm_segmentation=False)
        self.assertEqual(plan.source, "single")
        self.assertFalse(plan.is_multi)


if __name__ == "__main__":
    unittest.main()
