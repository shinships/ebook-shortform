import contextlib
import io
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

try:
    import requests  # noqa: F401
except ModuleNotFoundError:
    requests_stub = types.ModuleType("requests")
    requests_stub.post = lambda *args, **kwargs: None
    requests_stub.get = lambda *args, **kwargs: None
    sys.modules["requests"] = requests_stub

from ebook_translator.core import tts


class ResolveCastTests(unittest.TestCase):
    def test_unique_cast_for_active_engine_is_unchanged(self) -> None:
        cast = {"S1": "Minh Quân", "S2": "Ngọc Huyền", "HOST": "Anh Khôi"}

        self.assertEqual(tts._resolve_cast(cast, "vieneu"), cast)

    def test_intentional_host_voice_sharing_is_unchanged(self) -> None:
        cast = {"S1": "Minh Quân", "S2": "Ngọc Huyền", "HOST": "Minh Quân"}

        self.assertEqual(tts._resolve_cast(cast, "vieneu"), cast)

    def test_only_unsupported_non_host_is_converted_and_host_stays_pinned(self) -> None:
        cast = {"LEGACY": "Minh Quân", "KEEP": "maichi", "HOST": "giahuy"}

        resolved = tts._resolve_cast(cast, "zerotts")

        self.assertEqual(
            resolved,
            {"LEGACY": "quangminh", "KEEP": "maichi", "HOST": "giahuy"},
        )

    def test_conversion_is_deterministic(self) -> None:
        cast = {
            "S1": "Minh Quân",
            "S2": "Anh Khôi",
            "KEEP": "maichi",
            "HOST": "giahuy",
        }

        results = [tts._resolve_cast(cast, "zerotts") for _ in range(5)]

        self.assertTrue(all(result == results[0] for result in results[1:]))
        self.assertEqual(list(results[0]), list(cast))
        self.assertEqual(results[0]["HOST"], "giahuy")

    def test_unavailable_host_fails_instead_of_using_engine_default(self) -> None:
        cast = {"S1": "Minh Quân", "HOST": "Minh Quân"}

        with self.assertRaisesRegex(
            tts.HostVoiceUnavailableError,
            "Giọng HOST 'Minh Quân' không khả dụng trên engine 'zerotts'",
        ):
            tts._resolve_cast(cast, "zerotts")

    def test_fallback_does_not_render_with_a_substituted_host(self) -> None:
        cast = {"S1": "Ngọc Huyền", "HOST": "Minh Quân"}
        stderr = io.StringIO()

        with tempfile.TemporaryDirectory() as tmpdir:
            output_path = Path(tmpdir) / "episode.mp3"
            with (
                patch.object(tts, "_render_multivoice_numpy", return_value=False) as render_numpy,
                patch.object(tts, "_render_multivoice_vbee") as render_vbee,
                contextlib.redirect_stderr(stderr),
            ):
                result = tts.render_multivoice(
                    [("S1", "Xin chào")],
                    output_path,
                    cast,
                    engine="vieneu",
                    fallback=True,
                )

        self.assertFalse(result)
        self.assertEqual(render_numpy.call_count, 1)
        self.assertEqual(render_numpy.call_args.args[3], "vieneu")
        render_vbee.assert_not_called()
        self.assertIn("không tự động thay thế HOST", stderr.getvalue())

    def test_vieneu_default_voice_and_casting_matrix(self) -> None:
        self.assertEqual(tts.DEFAULT_FALLBACK_VOICE_VIENEU, "Xuân Vĩnh")

        # Video 2 Nam (Người nói nhiều / Người nói ít): Xuân Vĩnh / Minh Quân
        two_males = tts.pick_voices_for_cast(
            {"S1": "male", "S2": "male"},
            engine="vieneu",
            host_voice="Xuân Vĩnh",
        )
        self.assertEqual(two_males, {"S1": "Xuân Vĩnh", "S2": "Minh Quân"})

        # Video 1 Nam + 1 Nữ: Xuân Vĩnh / Thục Đoan
        male_female = tts.pick_voices_for_cast(
            {"S1": "male", "S2": "female"},
            engine="vieneu",
            host_voice="Xuân Vĩnh",
        )
        self.assertEqual(male_female, {"S1": "Xuân Vĩnh", "S2": "Thục Đoan"})

        # Video 2 Nữ (Người nói nhiều / Người nói ít): Thục Đoan / Trúc Ly
        two_females = tts.pick_voices_for_cast(
            {"S1": "female", "S2": "female"},
            engine="vieneu",
            host_voice="Xuân Vĩnh",
        )
        self.assertEqual(two_females, {"S1": "Thục Đoan", "S2": "Trúc Ly"})

        # Video 3+ giọng nam: thêm theo ưu tiên Adam, Thanh Bình
        four_males = tts.pick_voices_for_cast(
            {"S1": "male", "S2": "male", "S3": "male", "S4": "male"},
            engine="vieneu",
            host_voice="Xuân Vĩnh",
        )
        self.assertEqual(
            four_males,
            {
                "S1": "Xuân Vĩnh",
                "S2": "Minh Quân",
                "S3": "Adam",
                "S4": "Thanh Bình",
            },
        )


if __name__ == "__main__":
    unittest.main()
