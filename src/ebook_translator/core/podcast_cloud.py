"""podcast_cloud.py — Đồng bộ kênh podcast lên Cloudflare R2 và lưu trữ tập cũ trên Google Drive.

R2 phục vụ trực tiếp `podcast.homnayai.com` (custom domain của bucket), nên key trên R2
giữ nguyên đường dẫn mà podcast_server.py đang phục vụ: `feed.xml`, `cover.jpg`,
`audio/<file>.mp3`, `covers/<ảnh bìa tập>`. Tổng dung lượng R2 được giữ dưới
`R2_MAX_GB` (mặc định 9.5 GB, hạn mức miễn phí là 10 GB): tập cũ nhất bị gỡ khỏi
feed và xoá khỏi R2, nhưng chỉ khi đã có bản trên Drive archive (Drive for desktop).

Cấu hình trong .env:
    R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET
    R2_MAX_GB (tuỳ chọn), DRIVE_ARCHIVE_DIR (thư mục trong Google Drive for desktop)

Chạy tay:  python -m ebook_translator.core.podcast_cloud [--dry-run]
"""

from __future__ import annotations

import argparse
import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ebook_translator.core.podcast_rss import PODCASTS_DIR, PROJECT_DIR, _read_env_value

DEFAULT_R2_MAX_GB = 9.5
FEED_KEYS = ("feed.xml", "podcast.rss", "rss")
# Các URL ảnh bìa kênh mà podcast_server.py từng phục vụ — giữ đủ để link cũ không chết
CHANNEL_COVER_KEYS = ("cover.jpg", "cover_v2.jpg", "cover_v3.jpg", "cover_v4.jpg", "cover.png")
# Chỉ dọn trong các tiền tố này; không bao giờ đụng tới object khác trong bucket
PRUNABLE_PREFIXES = ("audio/", "covers/")


def _cfg(key: str) -> str:
    return (os.getenv(key, "") or _read_env_value(key)).strip()


def r2_enabled() -> bool:
    return all(_cfg(k) for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"))


def r2_max_bytes() -> int:
    try:
        gb = float(_cfg("R2_MAX_GB") or DEFAULT_R2_MAX_GB)
    except ValueError:
        gb = DEFAULT_R2_MAX_GB
    return int(gb * 1024**3)


def drive_archive_dir() -> Optional[Path]:
    raw = _cfg("DRIVE_ARCHIVE_DIR")
    return Path(raw).expanduser() if raw else None


def _r2_client():
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=f"https://{_cfg('R2_ACCOUNT_ID')}.r2.cloudflarestorage.com",
        aws_access_key_id=_cfg("R2_ACCESS_KEY_ID"),
        aws_secret_access_key=_cfg("R2_SECRET_ACCESS_KEY"),
        region_name="auto",
        config=Config(retries={"max_attempts": 5, "mode": "standard"}),
    )


def _episode_cover_path(ep: Dict[str, Any], covers_dir: Path) -> Optional[Path]:
    name = ep.get("cover_image")
    if not name:
        return None
    path = covers_dir / name
    return path if path.is_file() else None


def _channel_cover_path() -> Optional[Path]:
    for path in (PODCASTS_DIR / "cover.jpg", PROJECT_DIR / "covers" / "podcast_cover.jpg"):
        if path.is_file():
            return path
    return None


def select_within_budget(
    episodes: List[Dict[str, Any]],
    max_bytes: Optional[int] = None,
    covers_dir: Optional[Path] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Giữ các tập mới nhất (danh sách đã sắp mới → cũ) cho tới khi chạm ngân sách dung lượng.

    Ảnh bìa dùng chung giữa nhiều tập (vd các phần của cùng một video) chỉ tính một lần.
    Khi một tập không vừa, mọi tập cũ hơn cũng bị loại để feed không có lỗ hổng giữa chừng.
    """
    budget = r2_max_bytes() if max_bytes is None else max_bytes
    covers = covers_dir or (PODCASTS_DIR / "episode_covers")
    used = 0
    counted_covers: set[str] = set()
    kept: List[Dict[str, Any]] = []
    for i, ep in enumerate(episodes):
        cost = int(ep["file_size"])
        cover = _episode_cover_path(ep, covers)
        if cover is not None and cover.name not in counted_covers:
            cost += cover.stat().st_size
        if used + cost > budget:
            return kept, list(episodes[i:])
        used += cost
        if cover is not None:
            counted_covers.add(cover.name)
        kept.append(ep)
    return kept, []


def _copy_if_changed(src: Path, dst: Path) -> bool:
    if dst.is_file() and dst.stat().st_size == src.stat().st_size:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return True


def archive_to_drive(
    episodes: List[Dict[str, Any]],
    archive_dir: Optional[Path] = None,
    covers_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> int:
    """Copy MP3 + ảnh bìa của mọi tập vào Drive archive. Trả về số file đã (hoặc sẽ) copy."""
    target = archive_dir or drive_archive_dir()
    if target is None:
        print("⚠️ Chưa cấu hình DRIVE_ARCHIVE_DIR — bỏ qua lưu trữ Drive, và sẽ không xoá tập nào khỏi R2.")
        return 0
    covers = covers_dir or (PODCASTS_DIR / "episode_covers")
    copied = 0
    for ep in episodes:
        pairs = [(Path(ep["filepath"]), target / "audio" / ep["filename"])]
        cover = _episode_cover_path(ep, covers)
        if cover is not None:
            pairs.append((cover, target / "covers" / cover.name))
        for src, dst in pairs:
            if dry_run:
                if not (dst.is_file() and dst.stat().st_size == src.stat().st_size):
                    copied += 1
            elif _copy_if_changed(src, dst):
                copied += 1
    print(f"🗄️ Drive archive: {'sẽ copy' if dry_run else 'đã copy'} {copied} file mới vào {target}")
    return copied


def _list_objects(client, bucket: str) -> Dict[str, int]:
    objects: Dict[str, int] = {}
    token = None
    while True:
        kwargs = {"Bucket": bucket}
        if token:
            kwargs["ContinuationToken"] = token
        resp = client.list_objects_v2(**kwargs)
        for obj in resp.get("Contents", []):
            objects[obj["Key"]] = int(obj["Size"])
        if not resp.get("IsTruncated"):
            return objects
        token = resp.get("NextContinuationToken")


def _archived_size(archive_dir: Optional[Path], key: str) -> Optional[int]:
    if archive_dir is None:
        return None
    path = archive_dir / key
    return path.stat().st_size if path.is_file() else None


def sync_to_r2(
    kept: List[Dict[str, Any]],
    feed_path: Path,
    client=None,
    bucket: Optional[str] = None,
    archive_dir: Optional[Path] = None,
    covers_dir: Optional[Path] = None,
    channel_cover: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, List[str]]:
    """Đẩy tập còn thiếu lên R2, cập nhật feed, rồi dọn object không còn trong feed.

    Thứ tự upload file → feed → xoá đảm bảo feed không bao giờ trỏ tới file chưa có.
    """
    client = client or _r2_client()
    bucket = bucket or _cfg("R2_BUCKET")
    archive = archive_dir if archive_dir is not None else drive_archive_dir()
    covers = covers_dir or (PODCASTS_DIR / "episode_covers")
    cover_src = channel_cover if channel_cover is not None else _channel_cover_path()

    existing = _list_objects(client, bucket)

    wanted: Dict[str, Tuple[Path, str]] = {}
    for ep in kept:
        wanted[f"audio/{ep['filename']}"] = (Path(ep["filepath"]), "audio/mpeg")
        cover = _episode_cover_path(ep, covers)
        if cover is not None:
            wanted[f"covers/{cover.name}"] = (cover, "image/jpeg")
    if cover_src is not None:
        for key in CHANNEL_COVER_KEYS:
            wanted[key] = (cover_src, "image/jpeg")

    uploaded: List[str] = []
    for key, (src, ctype) in wanted.items():
        if existing.get(key) == src.stat().st_size:
            continue
        uploaded.append(key)
        if not dry_run:
            client.upload_file(
                str(src), bucket, key,
                ExtraArgs={"ContentType": ctype, "CacheControl": "public, max-age=86400"},
            )
            print(f"☁️ R2 ↑ {key}")

    if not dry_run:
        feed_bytes = feed_path.read_bytes()
        for key in FEED_KEYS:
            client.put_object(
                Bucket=bucket, Key=key, Body=feed_bytes,
                ContentType="application/rss+xml; charset=utf-8",
                CacheControl="public, max-age=300",
            )

    deleted: List[str] = []
    kept_back: List[str] = []
    for key, size in existing.items():
        if key in wanted or not key.startswith(PRUNABLE_PREFIXES):
            continue
        if _archived_size(archive, key) != size:
            kept_back.append(key)
            continue
        deleted.append(key)
        if not dry_run:
            client.delete_object(Bucket=bucket, Key=key)
            print(f"🧹 R2 ✗ {key} (đã có trên Drive)")

    if kept_back:
        print(f"⚠️ Giữ lại {len(kept_back)} file trên R2 vì chưa thấy bản trên Drive archive: {kept_back[:5]}")
    label = "Dự kiến" if dry_run else "Xong"
    print(f"☁️ R2 {label}: upload {len(uploaded)}, xoá {len(deleted)}, giữ lại {len(kept_back)}")
    return {"uploaded": uploaded, "deleted": deleted, "kept_back": kept_back}


def cloud_sync(
    all_episodes: List[Dict[str, Any]],
    kept: List[Dict[str, Any]],
    feed_path: Path,
    dry_run: bool = False,
) -> None:
    """Lưu trữ Drive rồi đồng bộ R2. Không bao giờ ném lỗi ra pipeline tạo tập."""
    try:
        archive_to_drive(all_episodes, dry_run=dry_run)
    except Exception as e:
        print(f"⚠️ Lỗi lưu trữ Drive: {e}")
    try:
        sync_to_r2(kept, feed_path, dry_run=dry_run)
    except Exception as e:
        print(f"⚠️ Lỗi đồng bộ R2: {e}")


def main() -> None:
    from ebook_translator.core.podcast_rss import update_podcast_feed, scan_podcast_episodes

    parser = argparse.ArgumentParser(description="Đồng bộ kênh podcast lên R2 + lưu trữ Drive")
    parser.add_argument("--dry-run", action="store_true", help="Chỉ in những gì sẽ upload/xoá")
    args = parser.parse_args()

    if not r2_enabled():
        raise SystemExit("Thiếu R2_ACCOUNT_ID / R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY / R2_BUCKET trong .env")

    if args.dry_run:
        episodes = scan_podcast_episodes()
        kept, pruned = select_within_budget(episodes)
        total = sum(int(e["file_size"]) for e in kept)
        print(f"📊 {len(episodes)} tập; giữ {len(kept)} tập mới nhất ({total / 1024**3:.2f} GB), gỡ {len(pruned)} tập cũ")
        for ep in pruned:
            print(f"   - gỡ: {ep['filename']}")
        cloud_sync(episodes, kept, PODCASTS_DIR / "feed.xml", dry_run=True)
    else:
        # update_podcast_feed() tự chọn tập theo ngân sách và gọi cloud_sync
        update_podcast_feed()


if __name__ == "__main__":
    main()
