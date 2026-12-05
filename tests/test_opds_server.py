import os
import sys
import tempfile
import unicodedata
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

os.environ.setdefault("OPDS_AUTH_TOKEN", "test-token")
import opds_server  # noqa: E402


def _make_epub(path: Path, title: str = "Sample Book") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("content.txt", title.encode("utf-8"))
    return path


class OPDSServerDedupTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.inbox = self.tmp / "Kindle"
        self.hearo = self.tmp / "output"
        self.inbox.mkdir()
        self.hearo.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_dedup_prefers_hearo_even_when_inbox_is_listed_first(self) -> None:
        _make_epub(self.inbox / "Book_short.epub", "inbox copy")
        _make_epub(self.hearo / "Book_short.epub", "hearo copy")
        sources = [
            ("inbox", str(self.inbox), {".epub", ".pdf"}),
            ("hearo", str(self.hearo), {".epub"}),
        ]

        books = opds_server.scan_books(sources)
        self.assertEqual(len(books), 1)
        self.assertEqual(books[0][0], "hearo")
        self.assertEqual(books[0][1], "Book_short.epub")

    def test_dedup_handles_unicode_nfd_vs_nfc_and_case(self) -> None:
        nfc_name = unicodedata.normalize("NFC", "Tóm_tắt_short.epub")
        nfd_name = unicodedata.normalize("NFD", "tóm_tắt_short.epub")
        _make_epub(self.hearo / nfc_name)
        _make_epub(self.inbox / nfd_name)
        sources = [
            ("inbox", str(self.inbox), {".epub", ".pdf"}),
            ("hearo", str(self.hearo), {".epub"}),
        ]

        books = opds_server.scan_books(sources)
        self.assertEqual(len(books), 1)
        self.assertEqual(books[0][0], "hearo")

    def test_distinct_inbox_and_hearo_books_both_appear(self) -> None:
        (self.inbox / "magazine.pdf").write_bytes(b"%PDF-1.4\n")
        _make_epub(self.inbox / "dropped.epub")
        _make_epub(self.hearo / "Summary_short.epub")
        sources = [
            ("inbox", str(self.inbox), {".epub", ".pdf"}),
            ("hearo", str(self.hearo), {".epub"}),
        ]

        books = opds_server.scan_books(sources)
        found = {(src, name) for src, name, _meta in books}
        self.assertEqual(
            found,
            {
                ("inbox", "magazine.pdf"),
                ("inbox", "dropped.epub"),
                ("hearo", "Summary_short.epub"),
            },
        )


if __name__ == "__main__":
    unittest.main()
