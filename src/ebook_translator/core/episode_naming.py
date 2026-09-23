"""Quy ước đặt tên tập podcast YouTube full-podcast: ngắn gọn, tiếng Anh.

Chốt quy ước (2026-09-23):
  - Không dùng "Chương"/"chapter" đầy đủ -> dùng "ch" (vd: ch1-7).
  - Không dùng "Phần N" đầy đủ -> dùng "pN" (vd: p1).
  - Tiêu đề hiển thị (title/metadata/RSS/markdown/Telegram) dùng tiếng Anh,
    dạng: "<Video Title> - ch<chapters> - p<part>".
  - Tên file (stem) là slug ASCII, underscore, ví dụ:
    "I_Did_It_8_Times_ch1-7_p1".

Các hàm ở đây thuần (pure), không I/O, dễ test độc lập với phần còn lại
của pipeline (scripts/make_yt_full_podcast.py, podcast_rss.py, telegram...).
"""

from __future__ import annotations

import re

# Số thứ tự phần viết bằng chữ tiếng Việt phổ biến -> số (fallback khi không
# tìm được chữ số trong part_name, vd "Phần Một").
_VI_NUMBER_WORDS = {
    "một": 1,
    "hai": 2,
    "ba": 3,
    "bốn": 4,
    "năm": 5,
    "sáu": 6,
    "bảy": 7,
    "tám": 8,
    "chín": 9,
    "mười": 10,
}


def format_chapter_label(chapter_spec: str | None) -> str:
    """Chuẩn hoá chapter_spec thành hậu tố ngắn kiểu 'ch1-7'.

    Ví dụ:
        "1-7"        -> "ch1-7"
        "6-8,10-12"  -> "ch6-8_10-12"
        "13"         -> "ch13"
        None / ""    -> ""
    """
    if not chapter_spec:
        return ""
    spec = chapter_spec.strip()
    if not spec:
        return ""
    # Giữ số và dấu gạch ngang, thay dấu phẩy/khoảng trắng bằng "_"
    normalized = re.sub(r"\s*,\s*", "_", spec)
    normalized = re.sub(r"\s+", "", normalized)
    # Loại bỏ ký tự lạ ngoài số/gạch ngang/underscore
    normalized = re.sub(r"[^0-9_\-]", "", normalized)
    normalized = normalized.strip("_-")
    if not normalized:
        return ""
    return f"ch{normalized}"


def format_part_label(part_name: str | None) -> str:
    """Rút gọn part_name thành hậu tố ngắn kiểu 'p1'.

    Ví dụ:
        "Phần 1"                         -> "p1"
        "Phần 2 (01:42:45 - Hết)"        -> "p2"
        "Part 3"                         -> "p3"
        "Phần Một"                       -> "p1"
        None / ""                        -> ""
        "Tập đặc biệt" (không có số)     -> "" (không đoán bừa)
    """
    if not part_name:
        return ""
    text = part_name.strip()
    if not text:
        return ""

    # Ưu tiên: số ngay sau từ phần/part/tập (bỏ qua phần còn lại trong ngoặc)
    m = re.search(r"(?:ph[aầ]n|part|t[aậ]p)\s*(\d+)", text, flags=re.I)
    if m:
        return f"p{int(m.group(1))}"

    # Fallback: chữ số tiếng Việt viết bằng chữ (vd "Phần Một")
    m2 = re.search(r"(?:ph[aầ]n|part|t[aậ]p)\s+([a-zà-ỹ]+)", text, flags=re.I)
    if m2:
        word = m2.group(1).strip().lower()
        if word in _VI_NUMBER_WORDS:
            return f"p{_VI_NUMBER_WORDS[word]}"

    # Fallback cuối: số đứng độc lập bất kỳ đâu trong chuỗi
    m3 = re.search(r"(\d+)", text)
    if m3:
        return f"p{int(m3.group(1))}"

    return ""


def slugify_english(text: str, max_len: int = 80) -> str:
    """Rút gọn một chuỗi (đã là tiếng Anh) thành slug ASCII an toàn cho tên file.

    - Giữ chữ/số, thay khoảng trắng và ký tự khác bằng "_"
    - Gộp nhiều "_" liên tiếp, cắt "_" ở đầu/cuối
    - Giới hạn độ dài `max_len`
    """
    if not text:
        return ""
    cleaned = re.sub(r"[^\w\s-]", "", text).strip()
    cleaned = re.sub(r"[-\s]+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned[:max_len]


def format_episode_split_label(episode_index: int | None, episode_count: int | None) -> str:
    """Hậu tố khi một video bị chia làm nhiều tập nghe do quá dài, vd 'e2'.

    Chỉ trả về giá trị khi thực sự có >1 tập (episode_count > 1); nếu không
    trả về "" (không thêm hậu tố thừa cho trường hợp 1 tập duy nhất).
    """
    if not episode_count or episode_count <= 1 or not episode_index:
        return ""
    return f"e{episode_index}"


def build_episode_display_title(
    base_title: str,
    chapter_spec: str | None = None,
    part_name: str | None = None,
    episode_index: int | None = None,
    episode_count: int | None = None,
) -> str:
    """Ghép tiêu đề hiển thị ngắn gọn kiểu 'I Did It 8 Times - ch1-7 - p1'.

    Dùng cho title/metadata, RSS, markdown companion và caption Telegram.
    Chỉ thêm các phần "- ch..." / "- p..." / "- eN" khi có dữ liệu tương ứng.
    """
    parts = [base_title.strip()] if base_title else []
    ch_label = format_chapter_label(chapter_spec)
    if ch_label:
        parts.append(ch_label)
    p_label = format_part_label(part_name)
    if p_label:
        parts.append(p_label)
    e_label = format_episode_split_label(episode_index, episode_count)
    if e_label:
        parts.append(e_label)
    return " - ".join(parts)


def build_episode_file_stem(
    base_title: str,
    chapter_spec: str | None = None,
    part_name: str | None = None,
    episode_index: int | None = None,
    episode_count: int | None = None,
    max_title_len: int = 60,
) -> str:
    """Ghép tên file (không đuôi mở rộng) kiểu 'I_Did_It_8_Times_ch1-7_p1'.

    Chapter/part/episode-split label được nối trực tiếp (không có underscore
    đôi) để giữ dạng ngắn gọn "ch1-7" thay vì "ch_1-7".
    """
    slug = slugify_english(base_title, max_len=max_title_len)
    ch_label = format_chapter_label(chapter_spec)
    p_label = format_part_label(part_name)
    e_label = format_episode_split_label(episode_index, episode_count)
    stem_parts = [p for p in [slug, ch_label, p_label, e_label] if p]
    return "_".join(stem_parts)
