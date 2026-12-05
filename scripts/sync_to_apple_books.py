#!/usr/bin/env python3
"""Đồng bộ epub tóm tắt/dịch từ output/ sang thư mục Books trên iCloud Drive.

Apple Books tự đẩy mọi file trong thư mục iCloud Books lên iPhone/iPad/Mac của bạn, nên
chỉ cần copy epub vào đó. Mỗi bản epub chỉ được copy MỘT lần (nhớ trong
logs/.books_synced.json): sách bạn đã xoá trong Books sẽ không tự hiện lại.

Cách dùng:
  python scripts/sync_to_apple_books.py             # copy epub mới
  python scripts/sync_to_apple_books.py --dry-run   # chỉ in những gì sẽ copy

Biến môi trường / .env: APPLE_BOOKS_DIR (mặc định thư mục iCloud Books).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path
from typing import Dict, List, Optional

PROJECT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = PROJECT_DIR / "output"
STATE_PATH = PROJECT_DIR / "logs" / ".books_synced.json"
DEFAULT_BOOKS_DIR = "~/Library/Mobile Documents/iCloud~com~apple~iBooks/Documents"
# File mới ghi trong khoảng này coi như đang được ghi dở, để lượt chạy sau nhặt
MIN_AGE_SECONDS = 15


def _env_value(key: str) -> str:
    value = os.environ.get(key, "").strip()
    if value:
        return value
    env_path = PROJECT_DIR / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if k.strip() == key:
                    return v.strip().strip("'\"")
    return ""


def books_dir() -> Path:
    return Path(_env_value("APPLE_BOOKS_DIR") or DEFAULT_BOOKS_DIR).expanduser()


def is_complete_epub(path: Path, min_age: float = MIN_AGE_SECONDS, now: Optional[float] = None) -> bool:
    """File đã ghi xong: đủ tuổi và là zip hợp lệ có mimetype epub."""
    now = time.time() if now is None else now
    try:
        if now - path.stat().st_mtime < min_age:
            return False
        with zipfile.ZipFile(path) as zf:
            return zf.read("mimetype").strip() == b"application/epub+zip"
    except (OSError, zipfile.BadZipFile, KeyError):
        return False


def _signature(path: Path) -> str:
    st = path.stat()
    return f"{st.st_size}:{int(st.st_mtime)}"


def _load_state(state_path: Path) -> Dict[str, str]:
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state_path: Path, state: Dict[str, str]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, state_path)


def _copy_atomic(src: Path, dst: Path) -> None:
    """Copy qua file tạm rồi đổi tên để Books/iCloud không bao giờ thấy file dở dang."""
    part = dst.with_name(dst.name + ".part")
    try:
        shutil.copy2(src, part)
        os.replace(part, dst)
    finally:
        part.unlink(missing_ok=True)


def sync(
    source_dir: Path,
    dest_dir: Path,
    state_path: Path = STATE_PATH,
    dry_run: bool = False,
    min_age: float = MIN_AGE_SECONDS,
    now: Optional[float] = None,
) -> Dict[str, List[str]]:
    """Copy epub trong source_dir sang dest_dir. Trả về {copied, skipped, pending, conflicts}."""
    result: Dict[str, List[str]] = {"copied": [], "skipped": [], "pending": [], "conflicts": []}
    state = _load_state(state_path)
    dest_key = str(dest_dir.resolve())
    changed = False
    if state and state.get("__dest__") != dest_key:
        state = {"__dest__": dest_key}
        changed = True

    for src in sorted(source_dir.glob("*.epub")):
        if not src.is_file():
            continue
        if not is_complete_epub(src, min_age, now):
            result["pending"].append(src.name)
            continue
        sig = _signature(src)
        if state.get(src.name) == sig:
            result["skipped"].append(src.name)
            continue

        dst = dest_dir / src.name
        if dst.is_dir():
            # Books đã import và biến epub thành package cùng tên — không đè lên được
            result["skipped"].append(src.name)
            state[src.name] = sig
            changed = True
            continue
        if dst.is_file() and src.name not in state and dst.stat().st_size != src.stat().st_size:
            # File cùng tên do bạn tự đặt vào Books, không phải bản ta từng copy → không đè
            result["conflicts"].append(src.name)
            continue
        if dst.is_file() and dst.stat().st_size == src.stat().st_size:
            result["skipped"].append(src.name)
            state[src.name] = sig
            changed = True
            continue

        if not dry_run:
            _copy_atomic(src, dst)
            state[src.name] = sig
            changed = True
        result["copied"].append(src.name)

    if changed and not dry_run:
        state["__dest__"] = dest_key
        _save_state(state_path, state)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Copy epub từ output/ vào thư mục iCloud Books")
    parser.add_argument("--dry-run", action="store_true", help="Chỉ in những gì sẽ copy")
    parser.add_argument("--source", type=Path, default=OUTPUT_DIR, help="Thư mục chứa epub (mặc định output/)")
    parser.add_argument("--dest", type=Path, default=None, help="Thư mục Books (mặc định APPLE_BOOKS_DIR)")
    args = parser.parse_args()

    dest = (args.dest or books_dir()).expanduser()
    if not dest.is_dir():
        print(f"❌ Không thấy thư mục Books: {dest}\n"
              "   Bật iCloud Drive + Books (System Settings → Apple ID → iCloud) hoặc đặt APPLE_BOOKS_DIR.",
              file=sys.stderr)
        return 1

    try:
        result = sync(args.source, dest, dry_run=args.dry_run)
    except PermissionError as e:
        print(f"❌ macOS chặn quyền ghi vào {dest}: {e}\n"
              "   Cấp Full Disk Access cho /bin/zsh hoặc python (System Settings → Privacy & Security).",
              file=sys.stderr)
        return 1

    verb = "sẽ copy" if args.dry_run else "đã copy"
    print(f"📚 Apple Books: {verb} {len(result['copied'])} epub mới, bỏ qua {len(result['skipped'])}, "
          f"chờ {len(result['pending'])} file đang ghi dở")
    for name in result["copied"]:
        print(f"   ↑ {name}")
    for name in result["conflicts"]:
        print(f"   ⚠️ {name}: đã có file cùng tên khác nội dung trong Books — không ghi đè")
    return 0


if __name__ == "__main__":
    sys.exit(main())
