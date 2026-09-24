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


def clean_video_title(title: str | None) -> str:
    """Cắt bỏ tiền tố "Series/Label:" và hậu tố "- Tác giả" / "| Tác giả" của
    tiêu đề video YouTube, chỉ giữ lại tiêu đề cốt lõi.

    Ví dụ:
        'Last Lecture Series: "How to Win Without Crushing Your Soul" - Graham Weaver'
            -> 'How to Win Without Crushing Your Soul'
        'Essentials: How to Access Your Creativity | Rick Rubin'
            -> 'How to Access Your Creativity'
        'How to Win' (không tiền tố/hậu tố) -> 'How to Win' (giữ nguyên)

    Cố ý CHỈ cắt tiền tố dạng "Nhãn:" khi phần còn lại sau dấu ':' vẫn còn nội
    dung đáng kể (>=3 ký tự), và chỉ cắt hậu tố khi có dấu ' - ' / ' | ' với
    khoảng trắng hai bên (tránh cắt nhầm dấu gạch nối bên trong một cụm từ,
    vd "Up-to-date"). Không đệ quy cắt nhiều lớp để tránh cắt quá tay.
    """
    if not title:
        return ""
    text = title.strip()
    if not text:
        return ""

    # 1. Cắt hậu tố cuối cùng dạng " - Tác giả" / " | Tác giả" (kể cả en-dash/em-dash).
    #    Tìm dấu phân tách CUỐI CÙNG trong chuỗi (rfind), không loại trừ dấu gạch
    #    nối nằm bên trong chính phần hậu tố (vd tên tác giả "Fei-Fei Li" vẫn phải
    #    được cắt đúng, vì " - " ở giữa "Humanity" và "Dr. Fei-Fei Li" mới là ranh
    #    giới thật, còn "-" trong "Fei-Fei" không có khoảng trắng bao quanh).
    m_suffix = None
    for sep in (" - ", " – ", " — ", " | "):
        idx = text.rfind(sep)
        if idx != -1 and (m_suffix is None or idx > m_suffix):
            m_suffix = idx
    if m_suffix is not None:
        candidate = text[:m_suffix].strip()
        suffix_part = text[m_suffix:].strip(" -–—|").strip()
        if len(candidate) >= 3 and len(suffix_part) >= 1:
            text = candidate

    # 2. Cắt tiền tố dạng "Nhãn:" ở đầu (chỉ 1 lớp, dấu ':' đầu tiên).
    m_prefix = re.match(r"^([^:]{1,60}):\s*(.+)$", text)
    if m_prefix:
        remainder = m_prefix.group(2).strip()
        if len(remainder) >= 3:
            text = remainder

    # 3. Bỏ dấu ngoặc kép bao quanh (thẳng lẫn kiểu in nghiêng "curly quotes").
    text = text.strip()
    quote_pairs = [('"', '"'), ("'", "'"), ("\u201c", "\u201d"), ("\u2018", "\u2019")]
    for lq, rq in quote_pairs:
        if len(text) >= 2 and text.startswith(lq) and text.endswith(rq):
            text = text[1:-1].strip()
            break

    return text or title.strip()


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
    include_chapter: bool = True,
) -> str:
    """Ghép tiêu đề hiển thị ngắn gọn kiểu 'I Did It 8 Times - ch1-7 - p1'.

    Dùng cho title/metadata, RSS, markdown companion và caption Telegram.
    Chỉ thêm các phần "- ch..." / "- p..." / "- eN" khi có dữ liệu tương ứng.
    """
    cleaned_title = clean_video_title(base_title)
    parts = [cleaned_title] if cleaned_title else []
    ch_label = format_chapter_label(chapter_spec) if include_chapter else ""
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
    include_chapter: bool = True,
) -> str:
    """Ghép tên file (không đuôi mở rộng) kiểu 'I_Did_It_8_Times_ch1-7_p1'.

    Chapter/part/episode-split label được nối trực tiếp (không có underscore
    đôi) để giữ dạng ngắn gọn "ch1-7" thay vì "ch_1-7".
    """
    slug = slugify_english(clean_video_title(base_title), max_len=max_title_len)
    ch_label = format_chapter_label(chapter_spec) if include_chapter else ""
    p_label = format_part_label(part_name)
    e_label = format_episode_split_label(episode_index, episode_count)
    stem_parts = [p for p in [slug, ch_label, p_label, e_label] if p]
    return "_".join(stem_parts)
