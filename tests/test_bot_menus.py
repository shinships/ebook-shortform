import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ebook_translator import bot_menus as menus  # noqa: E402

BOT_SOURCE = (ROOT / "scripts" / "telegram_inbound_bot.py").read_text(encoding="utf-8")

SETTINGS = {
    "engine": "zerotts",
    "voice": "maichi",
    "podcast_speed": 1.15,
    "model": "gemini-4-neon-medium",
    "default_mode": "ask",
}
VOICES = {
    "maichi": "HN - Mai Chi (Nữ Bắc, trẻ trung, kể chuyện)",
    "giahuy": "HN - Gia Huy (Nam Bắc, trẻ trung, trầm ấm)",
    "Minh Quân": "HN - Minh Quân (Nam Bắc, tự nhiên, sinh động - Mặc định VieNeu)",
    "hn_female_maiphuong_vdts_48k-fhg": "HN - Mai Phương (Nữ Bắc, nhẹ nhàng)",
}
LONG_TOKEN = "a1b2c3d4e5f6"


def _all_keyboards():
    tok = LONG_TOKEN
    yield menus.main_menu("status")[1]
    yield menus.settings_menu(SETTINGS, "Mai Chi", True)[1]
    yield menus.voice_menu("zerotts", "maichi", VOICES)[1]
    yield menus.engine_menu("zerotts")[1]
    yield menus.speed_menu(1.15)[1]
    yield menus.model_menu("gemini-4-neon-medium")[1]
    yield menus.mode_menu("ask")[1]
    yield menus.book_menu(tok)
    yield menus.book_more_menu(tok)
    yield menus.processed_book_menu(tok)
    yield menus.processed_book_more_menu(tok)
    yield menus.text_doc_menu(tok)
    yield menus.youtube_menu(tok, 12, " (Chương 3-5)")
    yield menus.article_menu(tok)
    yield menus.library_menu([f"Book_{i}_short" for i in range(20)], page=1)[1]


def test_callback_data_fits_telegram_limit():
    for kb in _all_keyboards():
        for data in menus.iter_callback_data(kb):
            assert len(data.encode("utf-8")) <= menus.CALLBACK_MAX_BYTES, data


def test_every_callback_action_is_routed_by_the_bot():
    for kb in _all_keyboards():
        for data in menus.iter_callback_data(kb):
            ns = data.split(":", 1)[0]
            if ns in ("nav", "set", "lib"):
                continue  # định tuyến bởi _handle_menu_callback
            assert f'"{ns}"' in BOT_SOURCE, f"không có handler cho {data}"


def test_screens_stay_small():
    def count(kb):
        return sum(len(r) for r in kb["inline_keyboard"])

    assert count(menus.main_menu("x")[1]) <= 6
    assert count(menus.book_menu("t")) <= 5
    assert count(menus.article_menu("t")) == 3
    assert count(menus.youtube_menu("t", 0)) == 3
    assert count(menus.youtube_menu("t", 4)) == 4


def test_each_emoji_has_one_meaning_in_content_menus():
    labels = [
        b["text"]
        for kb in (menus.book_menu("t"), menus.processed_book_menu("t"), menus.youtube_menu("t", 3), menus.article_menu("t"))
        for row in kb["inline_keyboard"]
        for b in row
    ]
    for label in labels:
        if label.startswith("🎧"):
            assert any(w in label.lower() for w in ("podcast", "nghe", "đọc")), label
        if label.startswith("📖"):
            assert "dịch" in label.lower(), label


def test_voice_menu_marks_current_and_links_engine():
    text, kb = menus.voice_menu("zerotts", "giahuy", VOICES)
    labels = [b["text"] for row in kb["inline_keyboard"] for b in row]
    assert "✅ Gia Huy · Nam Bắc" in labels
    assert "nav:engine" in menus.iter_callback_data(kb)
    assert "ZeroTTS" in text


def test_library_pagination():
    stems = [f"Book_{i}" for i in range(19)]
    text, kb = menus.library_menu(stems, page=0)
    data = menus.iter_callback_data(kb)
    assert "lib:page:1" in data and "lib:page:-1" not in data
    assert "(trang 1/3)" in text
    _, last = menus.library_menu(stems, page=99)
    assert "lib:page:1" in menus.iter_callback_data(last)  # trang cuối có nút "Trước"
    assert menus.library_key("Book_1") != menus.library_key("Book_2")


def test_ask_prompt_round_trip():
    text = menus.ask_prompt_text("Atomic_Habits.epub")
    assert menus.parse_ask_prompt(text) == "Atomic_Habits.epub"
    assert menus.parse_ask_prompt("tin nhắn khác") is None


def test_public_command_list_is_short_and_known():
    names = [c for c, _ in menus.PUBLIC_COMMANDS]
    assert len(names) == 8
    for name in names + [c for c, _ in menus.ADMIN_COMMANDS]:
        assert f'"/{name}"' in BOT_SOURCE, name


def test_match_file_action_books():
    m = menus.match_file_action
    assert m("tóm tắt giúp mình", is_text_doc=False) == "summarize"
    assert m("dịch", is_text_doc=False) == "translate"
    assert m("dịch và tóm tắt", is_text_doc=False) == "both"
    assert m("đọc thử chương đầu", is_text_doc=False) == "preview"
    # Podcast sách gốc dựng từ bản tóm tắt, giống nút trong menu
    assert m("podcast", is_text_doc=False) == "sum_pod"
    assert m("podcast chuyên sâu", is_text_doc=False) == "sum_deep_pod"
    assert m("podcast", is_text_doc=False, is_processed=True) == "pod_quick"


def test_match_file_action_avoids_substring_false_positives():
    m = menus.match_file_action
    assert m("chương 10 thôi", is_text_doc=False, allow_digits=True) is None
    assert m("thuật ngữ khó quá", is_text_doc=False) is None
    assert m("small", is_text_doc=False) is None
    assert m("1", is_text_doc=False) is None
    assert m("1", is_text_doc=False, allow_digits=True) == "summarize"


def test_match_file_action_text_docs():
    m = menus.match_file_action
    assert m("nghe", is_text_doc=True) == "pod_direct"
    assert m("podcast", is_text_doc=True) == "pod_quick"
    assert m("chuyên sâu", is_text_doc=True) == "pod_deep"


def test_every_file_action_is_routable():
    for action, (job_type, _) in menus.FILE_ACTIONS.items():
        assert f'"{job_type}"' in BOT_SOURCE, job_type
        assert f'"{action}"' in BOT_SOURCE, action  # nút Thử lại dùng lại action


def test_classify_file():
    assert menus.classify_file("Notes.md") == (True, False)
    assert menus.classify_file("Book_short.epub") == (False, True)
    assert menus.classify_file("Book.vi.epub") == (False, True)
    assert menus.classify_file("Book.pdf") == (False, False)


def test_default_model_is_gemini_4_neon_medium():
    assert menus.MODEL_CHOICES[0][0] == "gemini-4-neon-medium"
    codes = [code for code, _ in menus.MODEL_CHOICES]
    assert "gemini-4-carbon-medium" in codes
    assert "gemini-4-hydrogen-medium" in codes
