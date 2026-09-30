import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ebook_translator.core.podcast_cloud import (
    CHANNEL_COVER_KEYS,
    check_r2,
    describe_feed_origin,
    notify_failure,
    select_within_budget,
    sync_to_r2,
)


class FakeS3:
    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.deleted = []
        self.put_keys = []

    def head_bucket(self, Bucket):
        if getattr(self, "broken", False):
            raise PermissionError("AccessDenied")

    def list_objects_v2(self, **kwargs):
        return {"Contents": [{"Key": k, "Size": v} for k, v in self.objects.items()], "IsTruncated": False}

    def upload_file(self, src, bucket, key, ExtraArgs=None):
        self.objects[key] = Path(src).stat().st_size

    def put_object(self, Bucket, Key, Body, **kwargs):
        self.put_keys.append(Key)
        self.objects[Key] = len(Body)

    def delete_object(self, Bucket, Key):
        self.deleted.append(Key)
        self.objects.pop(Key, None)


def _write(path: Path, size: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


class CloudTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.covers = self.tmp / "episode_covers"
        self.covers.mkdir()
        self.archive = self.tmp / "archive"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def ep(self, name: str, size: int, cover: str | None = None) -> dict:
        path = _write(self.tmp / "audio" / name, size)
        return {"filename": name, "filepath": str(path), "file_size": size, "cover_image": cover}


class SelectWithinBudgetTests(CloudTestCase):
    def test_keeps_newest_until_budget(self) -> None:
        eps = [self.ep("new.mp3", 40), self.ep("mid.mp3", 40), self.ep("old.mp3", 40)]
        kept, pruned = select_within_budget(eps, max_bytes=100, covers_dir=self.covers)
        self.assertEqual([e["filename"] for e in kept], ["new.mp3", "mid.mp3"])
        self.assertEqual([e["filename"] for e in pruned], ["old.mp3"])

    def test_stops_at_first_episode_that_does_not_fit(self) -> None:
        # Tập nhỏ hơn nằm sau tập quá khổ cũng bị gỡ để feed không có lỗ hổng
        eps = [self.ep("a.mp3", 50), self.ep("big.mp3", 80), self.ep("small.mp3", 10)]
        kept, pruned = select_within_budget(eps, max_bytes=100, covers_dir=self.covers)
        self.assertEqual([e["filename"] for e in kept], ["a.mp3"])
        self.assertEqual(len(pruned), 2)

    def test_shared_cover_counted_once(self) -> None:
        _write(self.covers / "show.jpg", 20)
        eps = [self.ep("p2.mp3", 30, "show.jpg"), self.ep("p1.mp3", 30, "show.jpg")]
        kept, pruned = select_within_budget(eps, max_bytes=80, covers_dir=self.covers)
        self.assertEqual(len(kept), 2)
        self.assertEqual(pruned, [])


class SyncToR2Tests(CloudTestCase):
    def sync(self, kept, s3):
        feed = _write(self.tmp / "feed.xml", 10)
        cover = _write(self.tmp / "cover.jpg", 4)
        return sync_to_r2(
            kept, feed, client=s3, bucket="b", archive_dir=self.archive,
            covers_dir=self.covers, channel_cover=cover,
        )

    def test_uploads_missing_and_publishes_feed(self) -> None:
        s3 = FakeS3({"audio/new.mp3": 1})  # khác dung lượng → upload lại
        result = self.sync([self.ep("new.mp3", 5)], s3)
        self.assertEqual(result["uploaded"], ["audio/new.mp3", *CHANNEL_COVER_KEYS])
        self.assertEqual(s3.put_keys, ["feed.xml", "podcast.rss", "rss"])

    def test_skips_files_already_on_r2(self) -> None:
        s3 = FakeS3({"audio/same.mp3": 5, **{k: 4 for k in CHANNEL_COVER_KEYS}})
        result = self.sync([self.ep("same.mp3", 5)], s3)
        self.assertEqual(result["uploaded"], [])

    def test_prunes_only_when_archived_on_drive(self) -> None:
        _write(self.archive / "audio" / "archived.mp3", 7)
        s3 = FakeS3({"audio/archived.mp3": 7, "audio/not_archived.mp3": 9, "notes/other.txt": 3})
        result = self.sync([self.ep("new.mp3", 5)], s3)
        self.assertEqual(s3.deleted, ["audio/archived.mp3"])
        self.assertEqual(result["kept_back"], ["audio/not_archived.mp3"])
        self.assertIn("notes/other.txt", s3.objects)

    def test_archive_size_mismatch_blocks_delete(self) -> None:
        _write(self.archive / "audio" / "partial.mp3", 3)
        s3 = FakeS3({"audio/partial.mp3": 9})
        self.sync([], s3)
        self.assertEqual(s3.deleted, [])

    def test_empty_kept_never_touches_r2(self) -> None:
        # Ổ lưu trữ chưa mount → 0 tập: không được ghi feed rỗng đè feed đang phát
        _write(self.archive / "audio" / "old.mp3", 7)
        s3 = FakeS3({"audio/old.mp3": 7})
        result = self.sync([], s3)
        self.assertEqual(result, {"uploaded": [], "deleted": [], "kept_back": []})
        self.assertEqual(s3.put_keys, [])
        self.assertEqual(s3.deleted, [])
        self.assertIn("audio/old.mp3", s3.objects)


class CheckR2Tests(CloudTestCase):
    def check(self, s3, headers, feed_size=10):
        feed = _write(self.tmp / "feed.xml", feed_size)
        return check_r2(
            client=s3, bucket="b", feed_path=feed, public_url="https://example.test/feed.xml",
            fetch_public=lambda url: (200, headers),
        )

    def test_ok_when_feed_matches_and_served_by_r2(self) -> None:
        s3 = FakeS3({"feed.xml": 10, "audio/a.mp3": 5})
        self.assertTrue(self.check(s3, {"content-type": "application/rss+xml; charset=utf-8"}))

    def test_fails_when_feed_missing_on_r2(self) -> None:
        self.assertFalse(self.check(FakeS3({}), {"content-type": "application/rss+xml"}))

    def test_fails_when_feed_differs_from_local(self) -> None:
        s3 = FakeS3({"feed.xml": 99})
        self.assertFalse(self.check(s3, {"content-type": "application/rss+xml"}))

    def test_fails_when_bucket_unreachable(self) -> None:
        s3 = FakeS3({"feed.xml": 10})
        s3.broken = True
        self.assertFalse(self.check(s3, {"content-type": "application/rss+xml"}))

    def test_describe_feed_origin(self) -> None:
        self.assertIn("R2", describe_feed_origin({"content-type": "application/rss+xml; charset=utf-8"}))
        self.assertIn("tunnel", describe_feed_origin({"content-type": "application/xml; charset=utf-8"}))
        self.assertEqual(describe_feed_origin({}), "không xác định")


class NotifyFailureTests(CloudTestCase):
    def test_no_credentials_means_no_alert_and_no_state(self) -> None:
        state = self.tmp / "alert"
        with mock.patch("ebook_translator.core.podcast_cloud._cfg", return_value=""):
            self.assertFalse(notify_failure("boom", state_path=state, now=1000.0))
        self.assertFalse(state.exists())

    def test_cooldown_suppresses_repeat_alert(self) -> None:
        state = self.tmp / "alert"
        state.write_text("1000.0")
        with mock.patch("ebook_translator.core.podcast_cloud._cfg", return_value="x"), \
                mock.patch("requests.post") as post:
            self.assertFalse(notify_failure("boom", state_path=state, now=1000.0 + 60))
            post.assert_not_called()

    def test_sends_after_cooldown_and_records_time(self) -> None:
        state = self.tmp / "alert"
        state.write_text("1000.0")
        with mock.patch("ebook_translator.core.podcast_cloud._cfg", return_value="9"), \
                mock.patch("requests.post") as post:
            self.assertTrue(notify_failure("boom", state_path=state, now=1000.0 + 7200))
            post.assert_called_once()
        self.assertEqual(float(state.read_text()), 1000.0 + 7200)


if __name__ == "__main__":
    unittest.main()
