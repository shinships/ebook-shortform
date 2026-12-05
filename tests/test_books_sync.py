import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from ebook_translator.models import Book
from ebook_translator.writers.epub_writer import stable_identifier
import sync_to_apple_books as books

OLD = 1_000.0  # mtime cũ để qua ngưỡng "đang ghi dở"
NOW = 10_000.0


def make_epub(path: Path, body: bytes = b"x", mtime: float = OLD) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("content.txt", body)
    os.utime(path, (mtime, mtime))
    return path


class BooksSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.src = self.tmp / "output"
        self.dst = self.tmp / "books"
        self.dst.mkdir()
        self.state = self.tmp / "logs" / "state.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_sync(self, **kw):
        return books.sync(self.src, self.dst, state_path=self.state, now=NOW, **kw)

    def test_copies_new_epub_once(self) -> None:
        make_epub(self.src / "a_short.epub")
        self.assertEqual(self.run_sync()["copied"], ["a_short.epub"])
        self.assertTrue((self.dst / "a_short.epub").is_file())
        self.assertEqual(self.run_sync()["copied"], [])  # lần 2: không copy lại

    def test_deleted_from_books_is_not_recopied(self) -> None:
        make_epub(self.src / "a_short.epub")
        self.run_sync()
        (self.dst / "a_short.epub").unlink()  # bạn xoá sách trong Books
        result = self.run_sync()
        self.assertEqual(result["copied"], [])
        self.assertFalse((self.dst / "a_short.epub").exists())

    def test_new_version_of_delivered_book_is_copied(self) -> None:
        make_epub(self.src / "a_short.epub", b"v1")
        self.run_sync()
        make_epub(self.src / "a_short.epub", b"version-two-longer")
        self.assertEqual(self.run_sync()["copied"], ["a_short.epub"])
        self.assertEqual(
            (self.dst / "a_short.epub").stat().st_size, (self.src / "a_short.epub").stat().st_size
        )

    def test_existing_package_directory_is_treated_as_imported(self) -> None:
        make_epub(self.src / "a_short.epub")
        (self.dst / "a_short.epub").mkdir()  # Books đã import thành package
        result = self.run_sync()
        self.assertEqual(result["copied"], [])
        self.assertEqual(result["skipped"], ["a_short.epub"])
        self.assertTrue((self.dst / "a_short.epub").is_dir())

    def test_same_size_file_already_there_is_skipped(self) -> None:
        src = make_epub(self.src / "a_short.epub")
        (self.dst / "a_short.epub").write_bytes(src.read_bytes())
        self.assertEqual(self.run_sync()["skipped"], ["a_short.epub"])

    def test_foreign_file_with_same_name_is_not_overwritten(self) -> None:
        make_epub(self.src / "a_short.epub")
        (self.dst / "a_short.epub").write_bytes(b"user's own copy")
        result = self.run_sync()
        self.assertEqual(result["conflicts"], ["a_short.epub"])
        self.assertEqual((self.dst / "a_short.epub").read_bytes(), b"user's own copy")

    def test_incomplete_files_are_left_pending(self) -> None:
        make_epub(self.src / "fresh.epub", mtime=NOW - 1)  # vừa ghi xong 1 giây trước
        (self.src / "broken.epub").write_bytes(b"not a zip")
        os.utime(self.src / "broken.epub", (OLD, OLD))
        result = self.run_sync()
        self.assertEqual(sorted(result["pending"]), ["broken.epub", "fresh.epub"])
        self.assertEqual(list(self.dst.iterdir()), [])

    def test_dry_run_copies_nothing_and_saves_no_state(self) -> None:
        make_epub(self.src / "a_short.epub")
        self.assertEqual(self.run_sync(dry_run=True)["copied"], ["a_short.epub"])
        self.assertEqual(list(self.dst.iterdir()), [])
        self.assertFalse(self.state.exists())

    def test_no_partial_file_left_behind(self) -> None:
        make_epub(self.src / "a_short.epub")
        self.run_sync()
        self.assertEqual([p.name for p in self.dst.iterdir()], ["a_short.epub"])

    def test_ignores_non_epub_files(self) -> None:
        make_epub(self.src / "a_short.epub")
        (self.src / "notes.txt").write_text("hi")
        (self.src / "a_short.analysis.json").write_text("{}")
        self.assertEqual(self.run_sync()["copied"], ["a_short.epub"])

    def test_changing_dest_dir_resets_sync_history(self) -> None:
        dst1 = self.tmp / "books1"
        dst2 = self.tmp / "books2"
        dst1.mkdir()
        dst2.mkdir()
        make_epub(self.src / "a_short.epub")

        self.assertEqual(books.sync(self.src, dst1, state_path=self.state, now=NOW)["copied"], ["a_short.epub"])
        (dst1 / "a_short.epub").unlink()
        self.assertEqual(books.sync(self.src, dst1, state_path=self.state, now=NOW)["copied"], [])

        # Đổi sang thư mục đích mới (vd. ~/Documents/Kindle): phải copy lại 1 lần rồi mới nhớ lịch sử xoá
        self.assertEqual(books.sync(self.src, dst2, state_path=self.state, now=NOW)["copied"], ["a_short.epub"])
        self.assertTrue((dst2 / "a_short.epub").is_file())
        (dst2 / "a_short.epub").unlink()
        self.assertEqual(books.sync(self.src, dst2, state_path=self.state, now=NOW)["copied"], [])

    def test_legacy_state_without_dest_key_resets_for_new_dest(self) -> None:
        make_epub(self.src / "a_short.epub")
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps({"a_short.epub": "123:456"}), encoding="utf-8")

        result = self.run_sync()
        self.assertEqual(result["copied"], ["a_short.epub"])
        saved = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(saved.get("__dest__"), str(self.dst.resolve()))


class StableIdentifierTests(unittest.TestCase):
    def book(self, **kw) -> Book:
        base = dict(title="Deep Work", author="Cal Newport", language="vi", title_translated="Làm việc sâu")
        base.update(kw)
        return Book(**base)

    def test_same_book_same_identifier(self) -> None:
        self.assertEqual(stable_identifier(self.book()), stable_identifier(self.book()))

    def test_summary_and_translation_do_not_collide(self) -> None:
        summary = self.book(title="Làm việc sâu — Tóm tắt", title_translated="")
        self.assertNotEqual(stable_identifier(summary), stable_identifier(self.book()))

    def test_identifier_stable_across_processes(self) -> None:
        import subprocess

        code = (
            "import sys; sys.path.insert(0, %r);"
            "from ebook_translator.models import Book;"
            "from ebook_translator.writers.epub_writer import stable_identifier;"
            "print(stable_identifier(Book(title='Deep Work', author='Cal Newport', language='vi', title_translated='Làm việc sâu')))"
        ) % str(ROOT / "src")
        outs = {subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip() for _ in range(2)}
        self.assertEqual(len(outs), 1)
        self.assertEqual(outs.pop(), stable_identifier(self.book()))


if __name__ == "__main__":
    unittest.main()
