"""Menu và bàn phím inline của Telegram bot.

Toàn bộ là hàm thuần (không gọi mạng, không đọc settings toàn cục) để test được
và để mọi màn hình dùng chung một bộ nhãn.

Quy ước emoji — mỗi emoji chỉ mang MỘT nghĩa:
    📘 tóm tắt chữ · 🎧 audio · 📖 dịch · ⚙️ cài đặt · ‹ quay lại

Quy ước callback_data của menu mới: ``ns:action[:arg]``
    nav:<màn hình>[:arg]   chuyển màn hình (sửa tại chỗ tin nhắn cũ)
    set:<khoá>:<giá trị>   đổi một cài đặt rồi quay về hub /settings
    lib:<page|get>:<arg>   thư viện sách
Nút tác vụ cho file/link giữ định dạng cũ ``<action>:<token>`` để hàng đợi job
và các tin nhắn đã gửi trước đó vẫn hoạt động.
"""

from __future__ import annotations

import hashlib
from typing import Any, Iterable

Keyboard = dict[str, Any]

# Telegram từ chối callback_data dài hơn 64 byte.
CALLBACK_MAX_BYTES = 64

ENGINE_LABELS = {
    "zerotts": "ZeroTTS",
    "vieneu": "VieNeu",
    "vbee": "Vbee Cloud",
}
ENGINE_NOTES = {
    "zerotts": "chạy real-time trên CPU, khuyên dùng",
    "vieneu": "on-device, hỗ trợ clone giọng",
    "vbee": "Cloud API, cần key",
}

SPEED_CHOICES = (1.1, 1.15, 1.2)

MODEL_CHOICES: list[tuple[str, str]] = [
    ("gemini-4-neon-medium", "Gemini 4 Neon (Medium)"),
    ("gemini-4-neon-high", "Gemini 4 Neon (High)"),
    ("gemini-4-carbon-medium", "Gemini 4 Carbon (Medium)"),
    ("gemini-4-carbon-high", "Gemini 4 Carbon (High)"),
    ("gemini-4-hydrogen-medium", "Gemini 4 Hydrogen (Medium)"),
    ("deepseek-chat", "DeepSeek V3"),
    ("deepseek-reasoner", "DeepSeek R1"),
]

MODE_LABELS = {
    "ask": "Hỏi bằng nút",
    "summarize": "Tự tóm tắt",
    "translate": "Tự dịch",
    "both": "Dịch + tóm tắt",
}

# Lệnh hiện trong ô gợi ý "/" của Telegram. Các lệnh cũ (/voice, /engine,
# /podcast...) vẫn chạy như alias ẩn.
PUBLIC_COMMANDS: list[tuple[str, str]] = [
    ("menu", "📋 Menu chính"),
    ("library", "📚 Thư viện sách đã xử lý"),
    ("quick", "📘 Tóm tắt 1 trang: /quick <tên sách>"),
    ("ask", "💬 Hỏi đáp về sách (reply vào file)"),
    ("recommend", "🌟 Gợi ý sách tuần này"),
    ("rss", "🎧 Nghe trên Apple Podcasts / CarPlay"),
    ("settings", "⚙️ Cài đặt giọng đọc, model, chế độ"),
    ("status", "🟢 Trạng thái & hàng đợi"),
]

ADMIN_COMMANDS: list[tuple[str, str]] = [
    ("jobs", "🔐 Xem hàng đợi job"),
    ("job", "🔐 Chi tiết một job"),
    ("retry", "🔐 Thử lại job lỗi tạm thời"),
    ("review", "🔐 Xác nhận delivery UNKNOWN"),
    ("cancel", "🔐 Huỷ job chưa chạy"),
    ("heal", "🔐 Tự sửa lỗi hệ thống"),
    ("heallog", "🔐 Lịch sử tự sửa lỗi"),
    ("cover", "🔐 Đặt ảnh bìa podcast"),
    ("podcast_title", "🔐 Đổi tên kênh podcast"),
    ("podcast_author", "🔐 Đổi tác giả kênh podcast"),
]

ASK_PROMPT_MARKER = "💬 Câu hỏi về sách:"

LIBRARY_PAGE_SIZE = 8


def btn(text: str, data: str) -> dict[str, str]:
    return {"text": text, "callback_data": data}


def url_btn(text: str, url: str) -> dict[str, str]:
    return {"text": text, "url": url}


def keyboard(rows: Iterable[Iterable[dict[str, str]]]) -> Keyboard:
    return {"inline_keyboard": [list(r) for r in rows if r]}


def iter_callback_data(kb: Keyboard) -> list[str]:
    """Mọi callback_data trong một bàn phím (bỏ qua nút URL)."""
    return [
        b["callback_data"]
        for row in kb.get("inline_keyboard", [])
        for b in row
        if "callback_data" in b
    ]


def _check(mark: bool) -> str:
    return "✅ " if mark else ""


def _back(target: str = "nav:settings") -> list[dict[str, str]]:
    return [btn("‹ Quay lại", target)]


def speed_label(speed: float) -> str:
    return f"{float(speed):g}x"


def voice_short_label(description: str, fallback: str) -> str:
    """'HN - Mai Chi (Nữ Bắc, trẻ trung, ...)' -> 'Mai Chi · Nữ Bắc'."""
    desc = description or ""
    if " - " in desc:
        desc = desc.split(" - ", 1)[1]
    name, _, rest = desc.partition(" (")
    name = name.strip() or fallback
    trait = rest.split(",", 1)[0].rstrip(")").strip()
    return f"{name} · {trait}" if trait else name


# ── Menu chính & cài đặt ──


def main_menu(status_line: str) -> tuple[str, Keyboard]:
    text = (
        "📚 <b>Hearo</b> — sách, bài viết, YouTube → tóm tắt &amp; podcast tiếng Việt\n\n"
        "• Gửi file <b>.epub / .pdf / .md</b> hoặc dán <b>link</b> bài báo / YouTube.\n"
        "• Bot hiện nút để chọn: 📘 tóm tắt · 🎧 podcast · 📖 dịch.\n\n"
        f"{status_line}"
    )
    kb = keyboard([
        [btn("📚 Thư viện", "nav:library"), btn("🌟 Gợi ý sách", "nav:recommend")],
        [btn("🎧 Nghe trên Apple Podcasts", "nav:rss")],
        [btn("⚙️ Cài đặt", "nav:settings"), btn("🟢 Trạng thái", "nav:status")],
        [btn("❓ Hướng dẫn", "nav:help")],
    ])
    return text, kb


def help_menu() -> tuple[str, Keyboard]:
    text = (
        "❓ <b>Hướng dẫn nhanh</b>\n\n"
        "📑 <b>Chọn nhiều chương (link YouTube có chapter)</b>\n"
        "<i>Cách 1 — bấm nút:</i> gửi link ➜ bấm <b>Chọn chương</b> ➜ bấm từng chương để tick ✅ "
        "(bấm lại để bỏ) ➜ <b>✅ Xong</b>.\n"
        "• <b>↔️ Lấp đầy</b>: tick cả dải giữa chương nhỏ nhất và lớn nhất.\n"
        "• <b>♻️ Bỏ chọn</b>: xoá hết lựa chọn.\n"
        "• Danh sách nút chỉ hiện các chương đầu; chương sau hãy gõ tay.\n\n"
        "<i>Cách 2 — gõ cùng link:</i>\n"
        "• <code>ch 9</code> — chương 9\n"
        "• <code>ch 9-11</code> — chương 9 đến 11\n"
        "• <code>ch 2, 5</code> — chương 2 và 5\n"
        "Ví dụ: <code>https://youtu.be/xxxx ch 20-22</code>\n\n"
        "📘 Gửi file <b>.epub / .pdf / .md</b> hoặc link bài báo để tóm tắt · podcast · dịch."
    )
    return text, keyboard([_back("nav:main")])


def status_line(settings: dict[str, Any], reader_name: str) -> str:
    engine = str(settings.get("engine", "zerotts"))
    return (
        f"⚙️ {MODE_LABELS.get(settings.get('default_mode', 'ask'), settings.get('default_mode'))}"
        f" · 🗣 {reader_name} ({ENGINE_LABELS.get(engine, engine)}, "
        f"{speed_label(settings.get('podcast_speed', 1.15))})"
        f" · 🧠 <code>{settings.get('model', MODEL_CHOICES[0][0])}</code>"
    )


def settings_menu(settings: dict[str, Any], reader_name: str, sponsor_enabled: bool) -> tuple[str, Keyboard]:
    engine = str(settings.get("engine", "zerotts"))
    model = str(settings.get("model", MODEL_CHOICES[0][0]))
    model_label = dict(MODEL_CHOICES).get(model, model)
    mode = str(settings.get("default_mode", "ask"))
    text = (
        "⚙️ <b>Cài đặt</b>\n"
        "Bấm một mục để đổi. Cài đặt áp dụng cho các job tiếp theo."
    )
    kb = keyboard([
        [
            btn(f"🗣 Giọng: {reader_name} ›", "nav:voice"),
            btn(f"⏩ Tốc độ: {speed_label(settings.get('podcast_speed', 1.15))} ›", "nav:speed"),
        ],
        [
            btn(f"🔊 Engine: {ENGINE_LABELS.get(engine, engine)} ›", "nav:engine"),
            btn(f"🧠 Model: {model_label} ›", "nav:model"),
        ],
        [
            btn(f"📥 Khi nhận file: {MODE_LABELS.get(mode, mode)} ›", "nav:mode"),
            btn(f"🚫 Cắt QC: {'Bật' if sponsor_enabled else 'Tắt'} ›", "nav:sponsor"),
        ],
        _back("nav:main"),
    ])
    return text, kb


def voice_menu(engine: str, current_voice: str, voices: dict[str, str]) -> tuple[str, Keyboard]:
    """voices: mã giọng -> mô tả, CHỈ của engine đang chọn."""
    items = [
        btn(f"{_check(code == current_voice)}{voice_short_label(desc, code)}", f"set:voice:{code}")
        for code, desc in voices.items()
        if len(f"set:voice:{code}".encode()) <= CALLBACK_MAX_BYTES
    ]
    rows = [items[i:i + 2] for i in range(0, len(items), 2)]
    rows.append([btn("🔊 Đổi engine ›", "nav:engine")])
    rows.append(_back())
    text = (
        f"🗣 <b>Giọng đọc</b> — engine <b>{ENGINE_LABELS.get(engine, engine)}</b>\n"
        "Muốn giọng của engine khác, bấm “Đổi engine”."
    )
    return text, keyboard(rows)


def engine_menu(current: str) -> tuple[str, Keyboard]:
    rows = [
        [btn(f"{_check(code == current)}{label} — {ENGINE_NOTES[code]}", f"set:engine:{code}")]
        for code, label in ENGINE_LABELS.items()
    ]
    rows.append(_back())
    return "🔊 <b>Công nghệ giọng đọc (TTS engine)</b>", keyboard(rows)


def speed_menu(current: float) -> tuple[str, Keyboard]:
    row = [
        btn(f"{_check(abs(float(current) - s) < 1e-6)}{speed_label(s)}", f"set:speed:{s:g}")
        for s in SPEED_CHOICES
    ]
    return "⏩ <b>Tốc độ đọc podcast</b>", keyboard([row, _back()])


def model_menu(current: str) -> tuple[str, Keyboard]:
    rows = [[btn(f"{_check(code == current)}{label}", f"set:model:{code}")] for code, label in MODEL_CHOICES]
    rows.append(_back())
    return "🧠 <b>Mô hình AI cho dịch &amp; tóm tắt</b>", keyboard(rows)


def mode_menu(current: str) -> tuple[str, Keyboard]:
    rows = [[btn(f"{_check(code == current)}{label}", f"set:mode:{code}")] for code, label in MODE_LABELS.items()]
    rows.append(_back())
    text = (
        "📥 <b>Khi nhận file sách</b>\n"
        "“Hỏi bằng nút” hiện menu mỗi lần; các chế độ khác tự chạy ngay "
        "(trừ file forward hoặc file đã xử lý)."
    )
    return text, keyboard(rows)


# ── Menu khi nhận nội dung ──

BOOK_PODCAST_NOTE = "🎧 Podcast sách được dựng từ bản tóm tắt Shortform (bạn nhận luôn file EPUB)."


def book_menu(token: str) -> Keyboard:
    """Sách gốc .epub/.pdf."""
    return keyboard([
        [btn("📘 Tóm tắt Shortform", f"sum:{token}"), btn("🎧 Podcast nhanh ~10'", f"sum_pod:{token}")],
        [btn("🎧 Podcast chuyên sâu ~25'", f"sum_deep_pod:{token}"), btn("📖 Dịch toàn văn", f"trans:{token}")],
        [btn("➕ Tuỳ chọn khác", f"nav:bkmore:{token}")],
    ])


def book_more_menu(token: str) -> Keyboard:
    return keyboard([
        [btn("📖📘 Dịch + Tóm tắt", f"both:{token}")],
        [btn("📖 Đọc thử 1 chương", f"prev:{token}")],
        [btn("‹ Quay lại", f"nav:bk:{token}")],
    ])


def processed_book_menu(token: str) -> Keyboard:
    """File đã là bản tóm tắt / bản dịch."""
    return keyboard([
        [btn("🎧 Podcast nhanh ~10'", f"pod_quick:{token}"), btn("🎧 Podcast chuyên sâu ~25'", f"pod_deep:{token}")],
        [btn("📘 Tóm tắt 1 trang", f"quick:{token}"), btn("💬 Hỏi đáp", f"ask:{token}")],
        [btn("➕ Tuỳ chọn khác", f"nav:pbmore:{token}")],
    ])


def processed_book_more_menu(token: str) -> Keyboard:
    return keyboard([
        [btn("📖 Dịch sang tiếng Việt", f"trans:{token}")],
        [btn("📘 Tóm tắt lại từ đầu", f"sum:{token}")],
        [btn("‹ Quay lại", f"nav:pb:{token}")],
    ])


def text_doc_menu(token: str) -> Keyboard:
    """File .md / .txt."""
    return keyboard([
        [btn("🎧 Đọc toàn văn", f"pod_direct:{token}")],
        [btn("🎧 Podcast nhanh ~10'", f"pod_quick:{token}"), btn("🎧 Podcast chuyên sâu ~25'", f"pod_deep:{token}")],
    ])


def youtube_menu(token: str, n_chapters: int = 0, segment_label: str = "", can_pick_chapters: bool = True) -> Keyboard:
    rows = [
        [btn(f"🎧 Nghe bản dịch đầy đủ{segment_label}", f"yt_pod_full:{token}")],
        [btn(f"🎧 Podcast tóm tắt{segment_label}", f"yt_pod_deep:{token}")],
        [btn(f"📖 Bản dịch chữ{segment_label}", f"art_trans:{token}")],
    ]
    if n_chapters and can_pick_chapters:
        rows.append([btn(f"📑 Chọn chương ({n_chapters})", f"yt_ch_list:{token}")])
    return keyboard(rows)


YOUTUBE_MENU_NOTE = (
    "🎧 <b>Bản dịch đầy đủ</b>: đọc trọn nội dung, đổi giọng theo từng người nói, "
    "cuối tập có phần phản biện. 🎧 <b>Podcast tóm tắt</b>: chắt lọc ý chính."
)


def article_menu(token: str) -> Keyboard:
    return keyboard([
        [btn("🎧 Nghe toàn văn", f"art_trans_pod:{token}")],
        [btn("🎧 Podcast tóm tắt", f"art_sum_pod:{token}")],
        [btn("📖 Bản dịch chữ", f"art_trans:{token}")],
    ])


# ── Thư viện ──


def library_key(stem: str) -> str:
    """Khoá ngắn, ổn định cho một cuốn sách (callback_data ≤ 64 byte)."""
    return hashlib.sha1(stem.encode("utf-8")).hexdigest()[:10]


def library_display_name(stem: str) -> str:
    clean = stem
    for suffix in ("_shortform", "_short", ".vi", "_vi", "_vn", "_VN", ".vn"):
        clean = clean.replace(suffix, "")
    return clean.replace("_", " ").strip()


def library_menu(stems: list[str], page: int = 0) -> tuple[str, Keyboard]:
    """stems: tên file EPUB (không đuôi), đã sắp xếp mới nhất trước."""
    total = len(stems)
    pages = max(1, -(-total // LIBRARY_PAGE_SIZE))
    page = min(max(0, page), pages - 1)
    shown = stems[page * LIBRARY_PAGE_SIZE:(page + 1) * LIBRARY_PAGE_SIZE]

    rows = []
    for stem in shown:
        icon = "📘" if "_short" in stem.lower() else "📖"
        name = library_display_name(stem)
        name = name if len(name) <= 38 else name[:37] + "…"
        rows.append([btn(f"{icon} {name}", f"lib:get:{library_key(stem)}")])

    nav = []
    if page > 0:
        nav.append(btn("‹ Trước", f"lib:page:{page - 1}"))
    if page < pages - 1:
        nav.append(btn("Sau ›", f"lib:page:{page + 1}"))
    rows.append(nav)
    rows.append(_back("nav:main"))

    text = (
        f"📚 <b>Thư viện</b> — {total} cuốn (trang {page + 1}/{pages})\n"
        "📘 bản tóm tắt · 📖 bản dịch. Bấm để nhận file EPUB."
    )
    return text, keyboard(rows)


def ask_prompt_text(file_name: str) -> str:
    return (
        f"{ASK_PROMPT_MARKER} {file_name}\n"
        "Trả lời (reply) tin nhắn này bằng câu hỏi của bạn."
    )


def parse_ask_prompt(text: str) -> str | None:
    """Lấy tên file từ tin nhắn nhắc hỏi đáp; None nếu không phải tin nhắn đó."""
    if not text or not text.startswith(ASK_PROMPT_MARKER):
        return None
    first_line = text.splitlines()[0]
    name = first_line[len(ASK_PROMPT_MARKER):].strip()
    return name or None


# ── Nhận diện tác vụ từ caption / tin nhắn reply vào file ──

# action -> (job_type, nhãn hiển thị). Dùng chung cho caption, reply chữ và nút.
FILE_ACTIONS: dict[str, tuple[str, str]] = {
    "summarize": ("summarize_book", "📘 Tóm tắt Shortform"),
    "translate": ("translate_book", "📖 Dịch toàn văn"),
    "both": ("both", "📖📘 Dịch + Tóm tắt"),
    "preview": ("preview_book", "📖 Đọc thử 1 chương"),
    "pod_quick": ("podcast_book_quick", "🎧 Podcast nhanh"),
    "pod_deep": ("podcast_book_deep", "🎧 Podcast chuyên sâu"),
    "pod_direct": ("podcast_book_direct", "🎧 Đọc toàn văn"),
    "sum_pod": ("sum_and_pod_quick", "🎧 Podcast nhanh (dựng từ bản tóm tắt)"),
    "sum_deep_pod": ("sum_and_pod_deep", "🎧 Podcast chuyên sâu (dựng từ bản tóm tắt)"),
}

_TRANSLATED_TAGS = (".vi.", "_vi.", ".vi_", ".vn.", "_vn.", ".vn_")
_TRANSLATED_SUFFIXES = (".vi.epub", "_vi.epub", ".vn.epub", "_vn.epub", "_vn.pdf")


def classify_file(file_name: str) -> tuple[bool, bool]:
    """(là file text .md/.txt, là file đã xử lý — bản tóm tắt hoặc bản dịch)."""
    name = (file_name or "").lower()
    is_text = name.endswith((".md", ".markdown", ".txt"))
    is_short = "_short" in name
    is_translated = any(t in name for t in _TRANSLATED_TAGS) or name.endswith(_TRANSLATED_SUFFIXES)
    return is_text, is_short or is_translated


def _has(text: str, words: Iterable[str]) -> bool:
    import re

    # Ranh giới từ Unicode: tránh "thu" khớp "thuật", "all" khớp "small".
    return any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text) for w in words)


def match_file_action(
    text: str,
    *,
    is_text_doc: bool,
    is_processed: bool = False,
    allow_digits: bool = False,
) -> str | None:
    """Đoán tác vụ người dùng muốn từ caption hoặc tin nhắn reply vào file.

    Thứ tự kiểm tra quan trọng: cụm cụ thể ("đọc thử", "chuyên sâu") phải đứng
    trước cụm chung ("đọc", "podcast"). Podcast của sách gốc được dựng từ bản
    tóm tắt (sum_pod / sum_deep_pod), giống nút trong menu.
    """
    t = (text or "").lower().strip()
    if not t:
        return None

    if allow_digits and t in {"1", "2", "3", "4"}:
        return {"1": "summarize", "2": "translate", "3": "both", "4": "preview"}[t]

    deep = _has(t, ["podcast sâu", "chuyên sâu", "deep", "deepdive", "podcast dài"])
    quick = _has(t, ["tinh gọn", "quick", "podcast nhanh"])
    podcast = _has(t, ["podcast", "vbee", "vieneu"])
    listen = _has(t, ["audio", "nghe", "mp3", "đọc", "đọc hết", "doc het", "voice", "toàn văn"])

    if is_text_doc:
        # File text: "nghe/đọc" = đọc nguyên văn; "podcast" = AI biên soạn lại.
        if deep:
            return "pod_deep"
        if quick or podcast:
            return "pod_quick"
        if listen:
            return "pod_direct"
    else:
        if _has(t, ["đọc thử", "thử", "preview", "sample"]):
            return "preview"
        if _has(t, ["đọc toàn văn", "doc toan van", "đọc hết", "doc het"]):
            return "pod_direct"
        if deep or quick or podcast or _has(t, ["audio", "nghe", "mp3", "đọc"]):
            if is_processed:
                return "pod_deep" if deep else "pod_quick"
            return "sum_deep_pod" if deep else "sum_pod"
        if _has(t, ["cả hai", "ca hai", "both", "dịch và tóm tắt", "dịch + tóm tắt"]):
            return "both"

    if _has(t, ["tóm tắt", "tom tat", "shortform", "summary", "brief"]):
        return "summarize"
    if _has(t, ["dịch", "dich", "translate", "toàn văn", "full"]):
        return "translate"
    return None
