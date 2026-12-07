"""Kiểm thử đồng bộ Podcast RSS Feed và chống gửi trùng thông báo Telegram."""

from __future__ import annotations

import datetime as dt
import importlib
import sys
import types
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from ebook_translator.core import podcast_cloud, podcast_rss
from ebook_translator.core.podcast_rss import (
    build_feed_update_message,
    feed_eligible_filenames,
    feed_enclosure_filenames,
    select_feed_episodes,
)


from xml.sax.saxutils import escape


def _write_feed_xml(feed_path: Path, urls: list[str]) -> Path:
    items = "\n".join(
        f'    <item><title>Ep {i}</title><enclosure url="{escape(u)}" length="204800" type="audio/mpeg"/></item>'
        for i, u in enumerate(urls, 1)
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0"><channel><title>Test</title>\n'
        f"{items}\n"
        "</channel></rss>\n"
    )
    feed_path.write_text(xml, encoding="utf-8")
    return feed_path


def test_feed_enclosure_filenames_parses_encoded_urls_and_query(tmp_path: Path) -> None:
    feed_path = _write_feed_xml(
        tmp_path / "feed.xml",
        [
            "https://podcast.example.com/audio/My%20Book_podcast.mp3?v=123",
            "https://podcast.example.com/audio/S%C3%A1ch%20Hay_chuyen_sau.mp3?v=999&cache=1",
            "https://podcast.example.com/audio/Plain_Episode.mp3",
            "https://podcast.example.com/other/ignored.mp3",
        ],
    )

    assert feed_enclosure_filenames(feed_path) == {
        "My Book_podcast.mp3",
        "Sách Hay_chuyen_sau.mp3",
        "Plain_Episode.mp3",
    }


def test_feed_enclosure_filenames_returns_empty_set_when_missing(tmp_path: Path) -> None:
    assert feed_enclosure_filenames(tmp_path / "does_not_exist.xml") == set()


def test_feed_enclosure_filenames_propagates_parse_error(tmp_path: Path) -> None:
    broken = tmp_path / "broken.xml"
    broken.write_text("<rss><channel><item></rss>", encoding="utf-8")
    with pytest.raises(ET.ParseError):
        feed_enclosure_filenames(broken)


def test_short_filtered_mp3_on_disk_is_not_considered_new(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """File MP3 >= 100KB nhưng bị scan_podcast_episodes loại (< 180s) không được tạo new_files."""
    kept_name = "Valid_Long_Episode_podcast.mp3"
    short_name = "The_Laws_of_Simplicity_2012_John_podcast_tinh_gon.mp3"

    # Đặt cả file hợp lệ lẫn file ngắn (>= 100KB) trên đĩa
    (tmp_path / kept_name).write_bytes(b"\x00" * (250 * 1024))
    (tmp_path / short_name).write_bytes(b"\x00" * (200 * 1024))
    feed_path = _write_feed_xml(
        tmp_path / "feed.xml",
        [f"https://podcast.example.com/audio/{kept_name}"],
    )

    monkeypatch.setattr(
        podcast_rss,
        "scan_podcast_episodes",
        lambda *_args, **_kwargs: [{"filename": kept_name, "file_size": 250 * 1024}],
    )

    eligible = feed_eligible_filenames()
    existing = feed_enclosure_filenames(feed_path)
    new_files = eligible - existing

    assert short_name not in eligible
    assert new_files == set()


def test_feed_eligible_filenames_respects_real_duration_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept_name = "Atomic_Habits_podcast_chuyen_sau.mp3"
    short_name = "The_Laws_of_Simplicity_2012_John_podcast_tinh_gon.mp3"
    (tmp_path / kept_name).write_bytes(b"\x00" * (250 * 1024))
    (tmp_path / short_name).write_bytes(b"\x00" * (200 * 1024))

    monkeypatch.setattr(
        podcast_rss,
        "get_audio_duration_seconds",
        lambda p: 147 if p.name == short_name else 600,
    )

    assert feed_eligible_filenames(tmp_path) == {kept_name}


def test_build_feed_update_message_returns_none_when_no_new_episodes() -> None:
    existing = {"a.mp3", "b.mp3"}
    assert build_feed_update_message(existing, {"a.mp3", "b.mp3"}, 2, 2) is None
    # Khi chỉ xóa bớt tập, cũng không được báo có tập mới
    assert build_feed_update_message(existing, {"a.mp3"}, 1, 2) is None


def test_build_feed_update_message_lists_only_added_files() -> None:
    old_set = {"ep1.mp3"}
    new_set = {"ep1.mp3", "ep3.mp3", "ep2.mp3"}
    msg = build_feed_update_message(old_set, new_set, new_count=3, old_count=1)

    assert msg is not None
    assert "3 tập" in msg
    assert "trước: 1" in msg
    assert "ep2.mp3" in msg
    assert "ep3.mp3" in msg
    assert "ep1.mp3" not in msg
    assert msg.index("ep2.mp3") < msg.index("ep3.mp3")


def test_build_feed_update_message_truncates_beyond_five_files() -> None:
    added = {f"ep_{i:02d}.mp3" for i in range(7)}
    msg = build_feed_update_message(set(), added, new_count=7, old_count=0)

    assert msg is not None
    for i in range(5):
        assert f"ep_{i:02d}.mp3" in msg
    assert "ep_05.mp3" not in msg
    assert "... và 2 tập khác" in msg


_MISSING = object()


def _stub_module(name: str, **attrs: object) -> types.ModuleType:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


@contextmanager
def _load_bot_class():
    requests = types.ModuleType("requests")
    requests.RequestException = type("RequestException", (Exception,), {})
    requests.get = lambda *a, **kw: None
    requests.post = lambda *a, **kw: None
    stubs = {
        "requests": requests,
        "ebook_translator.core.article": _stub_module(
            "ebook_translator.core.article",
            ArticleContent=object,
            TranslatedArticle=object,
            fetch_and_parse_article=lambda *a, **kw: None,
            generate_article_audio=lambda *a, **kw: None,
            translate_article=lambda *a, **kw: None,
        ),
        "ebook_translator.core.llm": _stub_module(
            "ebook_translator.core.llm",
            LLMClient=object,
            ANTIGRAVITY_DEFAULT_MODEL="gemini-4-neon-medium",
        ),
        "ebook_translator.core.tags": _stub_module(
            "ebook_translator.core.tags",
            format_tags=lambda *a, **kw: "",
            generate_topic_tags=lambda *a, **kw: [],
        ),
        "ebook_translator.core.sponsorblock": _stub_module(
            "ebook_translator.core.sponsorblock",
            ALL_CATEGORIES=[],
            CATEGORY_LABELS_VI={},
            DEFAULT_CATEGORIES=[],
        ),
        "ebook_translator.core.youtube": _stub_module(
            "ebook_translator.core.youtube",
            compact_chapter_spec=lambda *a, **kw: "",
            extract_time_from_url=lambda *a, **kw: None,
            format_time_str=lambda *a, **kw: "",
            get_youtube_chapters=lambda *a, **kw: [],
            is_youtube_url=lambda *a, **kw: False,
            parse_chapter_spec=lambda *a, **kw: [],
            youtube_to_article=lambda *a, **kw: None,
        ),
        "ebook_translator.recommender": _stub_module(
            "ebook_translator.recommender",
            CATEGORIES=[],
            SEED_RECOMMENDATIONS=[],
            book_recommender=object(),
        ),
        "generate_podcast": _stub_module(
            "generate_podcast",
            PODCASTS_DIR=ROOT / "output" / "podcasts",
            POPULAR_VOICES=[],
            VIENEU_POPULAR_VOICES=[],
            VOICE_TO_READER_NAME={},
            ZEROTTS_POPULAR_VOICES=[],
            call_tts=lambda *a, **kw: None,
            call_vieneu_tts=lambda *a, **kw: None,
            call_zerotts_tts=lambda *a, **kw: None,
            create_podcast_for_book=lambda *a, **kw: None,
            generate_podcast_script=lambda *a, **kw: None,
            generate_critique_section=lambda *a, **kw: None,
            build_full_podcast_turns=lambda *a, **kw: None,
            cast_notes_lines=lambda *a, **kw: [],
            render_full_podcast_episodes=lambda *a, **kw: None,
            get_reader_name=lambda *a, **kw: "",
            load_env=lambda *a, **kw: {},
            resolve_voice_code=lambda *a, **kw: None,
        ),
        "ebook_translator.core.speakers": _stub_module(
            "ebook_translator.core.speakers",
            detect_video_speakers=lambda *a, **kw: [],
            video_info_for=lambda *a, **kw: {},
        ),
        "ebook_translator.core.tts": _stub_module(
            "ebook_translator.core.tts",
            assign_overflow_voices=lambda turns, vm, **kw: vm,
            pick_voices_for_cast=lambda *a, **kw: [],
            describe_cast=lambda *a, **kw: "",
            list_voices_by_gender=lambda *a, **kw: [],
            voice_gender=lambda *a, **kw: "",
            ensure_under_telegram_limit=lambda *a, **kw: None,
            estimate_duration_sec=lambda *a, **kw: 0,
            podcast_bitrate_kbps=lambda *a, **kw: 96,
            audio_qa=lambda *a, **kw: {"ok": True, "problems": []},
            format_audio_qa=lambda *a, **kw: "",
            VBEE_POPULAR_VOICES={},
            DEFAULT_FALLBACK_VOICE_ZEROTTS="maichi",
            DEFAULT_FALLBACK_VOICE_VIENEU="Minh Quân",
            DEFAULT_FALLBACK_VOICE_VBEE="hn_female_maiphuong_vdts_48k-fhg",
        ),
    }
    prev_modules = {k: sys.modules.get(k, _MISSING) for k in stubs}
    prev_bot = sys.modules.pop("telegram_inbound_bot", _MISSING)
    sys.modules.update(stubs)
    try:
        mod = importlib.import_module("telegram_inbound_bot")
        yield mod, mod.TelegramBookBot
    finally:
        for k, prev in prev_modules.items():
            if prev is _MISSING:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = prev
        if prev_bot is _MISSING:
            sys.modules.pop("telegram_inbound_bot", None)
        else:
            sys.modules["telegram_inbound_bot"] = prev_bot


def test_daily_podcast_sync_loop_skips_regen_and_notify_for_filtered_short_mp3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept_name = "Existing_Episode.mp3"
    short_name = "The_Laws_of_Simplicity_2012_John_podcast_tinh_gon.mp3"
    (tmp_path / kept_name).write_bytes(b"\x00" * (250 * 1024))
    (tmp_path / short_name).write_bytes(b"\x00" * (200 * 1024))
    feed_path = _write_feed_xml(
        tmp_path / "feed.xml",
        [f"https://podcast.example.com/audio/{kept_name}"],
    )

    with _load_bot_class() as (bot_mod, bot_cls):
        bot = bot_cls.__new__(bot_cls)
        bot.running = True
        bot.settings = {"podcast_sync": {"enabled": True, "hour": 23}}
        bot.default_chat_id = 12345
        bot.default_topic_id = None

        sent: list[str] = []
        regen_calls: list[int] = []
        bot.send_message = lambda _chat, text, **_kw: sent.append(text)

        class FakeDateTime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 7, 8, 30, 0)

        monkeypatch.setattr(dt, "datetime", FakeDateTime)
        monkeypatch.setattr(podcast_rss, "PODCASTS_DIR", tmp_path)
        monkeypatch.setattr(
            podcast_rss,
            "scan_podcast_episodes",
            lambda *_a, **_kw: [{"filename": kept_name, "file_size": 250 * 1024}],
        )
        monkeypatch.setattr(
            podcast_rss,
            "update_podcast_feed",
            lambda *_a, **_kw: (regen_calls.append(1), feed_path)[1],
        )
        monkeypatch.setattr(bot_mod.time, "sleep", lambda _s: setattr(bot, "running", False))

        bot.daily_podcast_sync_loop()

    assert regen_calls == []
    assert sent == []


def test_daily_podcast_sync_loop_daily_full_sync_does_not_notify_when_feed_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept_name = "Existing_Episode.mp3"
    feed_path = _write_feed_xml(
        tmp_path / "feed.xml",
        [f"https://podcast.example.com/audio/{kept_name}"],
    )

    with _load_bot_class() as (bot_mod, bot_cls):
        bot = bot_cls.__new__(bot_cls)
        bot.running = True
        bot.settings = {"podcast_sync": {"enabled": True, "hour": 6}}
        bot.default_chat_id = 12345
        bot.default_topic_id = None

        sent: list[str] = []
        regen_calls: list[int] = []
        bot.send_message = lambda _chat, text, **_kw: sent.append(text)

        class FakeDateTime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 7, 9, 0, 0)

        monkeypatch.setattr(dt, "datetime", FakeDateTime)
        monkeypatch.setattr(podcast_rss, "PODCASTS_DIR", tmp_path)
        monkeypatch.setattr(
            podcast_rss,
            "scan_podcast_episodes",
            lambda *_a, **_kw: [{"filename": kept_name, "file_size": 250 * 1024}],
        )
        monkeypatch.setattr(
            podcast_rss,
            "update_podcast_feed",
            lambda *_a, **_kw: (regen_calls.append(1), feed_path)[1],
        )
        monkeypatch.setattr(bot_mod.time, "sleep", lambda _s: setattr(bot, "running", False))

        bot.daily_podcast_sync_loop()

    assert len(regen_calls) == 1
    assert sent == []


def test_daily_podcast_sync_loop_notifies_only_actually_added_episodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_ep = "Existing_Episode.mp3"
    new_ep = "Brand_New_Episode_podcast.mp3"
    feed_path = _write_feed_xml(
        tmp_path / "feed.xml",
        [f"https://podcast.example.com/audio/{old_ep}"],
    )

    def _fake_update_feed(*_a, **_kw) -> Path:
        return _write_feed_xml(
            feed_path,
            [
                f"https://podcast.example.com/audio/{new_ep}?v=1",
                f"https://podcast.example.com/audio/{old_ep}",
            ],
        )

    with _load_bot_class() as (bot_mod, bot_cls):
        bot = bot_cls.__new__(bot_cls)
        bot.running = True
        bot.settings = {"podcast_sync": {"enabled": True, "hour": 23}}
        bot.default_chat_id = 12345
        bot.default_topic_id = 99

        sent: list[tuple[int, str, int | None]] = []
        bot.send_message = lambda chat, text, thread_id=None, **_kw: sent.append((chat, text, thread_id))

        class FakeDateTime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 7, 8, 30, 0)

        monkeypatch.setattr(dt, "datetime", FakeDateTime)
        monkeypatch.setattr(podcast_rss, "PODCASTS_DIR", tmp_path)
        monkeypatch.setattr(
            podcast_rss,
            "scan_podcast_episodes",
            lambda *_a, **_kw: [
                {"filename": new_ep, "file_size": 250 * 1024},
                {"filename": old_ep, "file_size": 250 * 1024},
            ],
        )
        monkeypatch.setattr(podcast_rss, "update_podcast_feed", _fake_update_feed)
        monkeypatch.setattr(bot_mod.time, "sleep", lambda _s: setattr(bot, "running", False))

        bot.daily_podcast_sync_loop()

    assert len(sent) == 1
    chat_id, msg, topic_id = sent[0]
    assert chat_id == 12345
    assert topic_id == 99
    assert new_ep in msg
    assert old_ep not in msg
    assert "2 tập" in msg
    assert "trước: 1" in msg


def test_daily_podcast_sync_loop_corrupted_feed_regenerates_without_notifying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feed_path = tmp_path / "feed.xml"
    feed_path.write_text("<rss><channel><item></rss>", encoding="utf-8")
    regen_calls: list[int] = []

    def _fake_update_feed(*_a, **_kw) -> Path:
        regen_calls.append(1)
        return _write_feed_xml(
            feed_path,
            ["https://podcast.example.com/audio/Existing_Episode.mp3"],
        )

    with _load_bot_class() as (bot_mod, bot_cls):
        bot = bot_cls.__new__(bot_cls)
        bot.running = True
        bot.settings = {"podcast_sync": {"enabled": True, "hour": 23}}
        bot.default_chat_id = 12345
        bot.default_topic_id = None

        sent: list[str] = []
        bot.send_message = lambda _chat, text, **_kw: sent.append(text)

        class FakeDateTime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 7, 8, 30, 0)

        monkeypatch.setattr(dt, "datetime", FakeDateTime)
        monkeypatch.setattr(podcast_rss, "PODCASTS_DIR", tmp_path)
        monkeypatch.setattr(podcast_rss, "update_podcast_feed", _fake_update_feed)
        monkeypatch.setattr(bot_mod.time, "sleep", lambda _s: setattr(bot, "running", False))

        bot.daily_podcast_sync_loop()

    assert len(regen_calls) == 1
    assert sent == []


def test_daily_podcast_sync_loop_missing_feed_creates_without_notifying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feed_path = tmp_path / "feed.xml"
    assert not feed_path.exists()
    regen_calls: list[int] = []

    def _fake_update_feed(*_a, **_kw) -> Path:
        regen_calls.append(1)
        return _write_feed_xml(
            feed_path,
            [
                "https://podcast.example.com/audio/Ep_One.mp3",
                "https://podcast.example.com/audio/Ep_Two.mp3",
            ],
        )

    with _load_bot_class() as (bot_mod, bot_cls):
        bot = bot_cls.__new__(bot_cls)
        bot.running = True
        bot.settings = {"podcast_sync": {"enabled": True, "hour": 23}}
        bot.default_chat_id = 12345
        bot.default_topic_id = None

        sent: list[str] = []
        bot.send_message = lambda _chat, text, **_kw: sent.append(text)

        class FakeDateTime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 7, 8, 30, 0)

        monkeypatch.setattr(dt, "datetime", FakeDateTime)
        monkeypatch.setattr(podcast_rss, "PODCASTS_DIR", tmp_path)
        monkeypatch.setattr(podcast_rss, "update_podcast_feed", _fake_update_feed)
        monkeypatch.setattr(bot_mod.time, "sleep", lambda _s: setattr(bot, "running", False))

        bot.daily_podcast_sync_loop()

    assert len(regen_calls) == 1
    assert feed_path.exists()
    assert sent == []


def test_select_feed_episodes_and_eligible_filenames_apply_r2_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ep_new = {"filename": "Newest_Episode.mp3", "file_size": 300_000}
    ep_old = {"filename": "Pruned_Old_Episode.mp3", "file_size": 300_000}

    monkeypatch.setattr(podcast_rss, "scan_podcast_episodes", lambda *_a, **_kw: [ep_new, ep_old])
    monkeypatch.setattr(podcast_cloud, "r2_enabled", lambda: True)
    monkeypatch.setattr(podcast_cloud, "select_within_budget", lambda eps: ([eps[0]], eps[1:]))

    all_eps, feed_eps = select_feed_episodes()
    assert all_eps == [ep_new, ep_old]
    assert feed_eps == [ep_new]
    assert feed_eligible_filenames() == {"Newest_Episode.mp3"}


def test_daily_podcast_sync_loop_skips_regen_when_pruned_old_episode_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept_name = "Newest_Episode.mp3"
    pruned_name = "Pruned_Old_Episode.mp3"
    (tmp_path / kept_name).write_bytes(b"\x00" * 300_000)
    (tmp_path / pruned_name).write_bytes(b"\x00" * 300_000)
    feed_path = _write_feed_xml(
        tmp_path / "feed.xml",
        [f"https://podcast.example.com/audio/{kept_name}"],
    )

    ep_new = {"filename": kept_name, "file_size": 300_000}
    ep_old = {"filename": pruned_name, "file_size": 300_000}

    with _load_bot_class() as (bot_mod, bot_cls):
        bot = bot_cls.__new__(bot_cls)
        bot.running = True
        bot.settings = {"podcast_sync": {"enabled": True, "hour": 23}}
        bot.default_chat_id = 12345
        bot.default_topic_id = None

        sent: list[str] = []
        regen_calls: list[int] = []
        bot.send_message = lambda _chat, text, **_kw: sent.append(text)

        class FakeDateTime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 7, 8, 30, 0)

        monkeypatch.setattr(dt, "datetime", FakeDateTime)
        monkeypatch.setattr(podcast_rss, "PODCASTS_DIR", tmp_path)
        monkeypatch.setattr(podcast_rss, "scan_podcast_episodes", lambda *_a, **_kw: [ep_new, ep_old])
        monkeypatch.setattr(podcast_cloud, "r2_enabled", lambda: True)
        monkeypatch.setattr(podcast_cloud, "select_within_budget", lambda eps: ([ep_new], [ep_old]))
        monkeypatch.setattr(
            podcast_rss,
            "update_podcast_feed",
            lambda *_a, **_kw: (regen_calls.append(1), feed_path)[1],
        )
        monkeypatch.setattr(bot_mod.time, "sleep", lambda _s: setattr(bot, "running", False))

        bot.daily_podcast_sync_loop()

    assert regen_calls == []
    assert sent == []


def test_update_podcast_feed_passes_all_and_budget_episodes_to_cloud_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _make_ep(name: str) -> dict:
        p = tmp_path / name
        p.write_bytes(b"\x00" * 250_000)
        return {
            "filename": name,
            "filepath": str(p),
            "title": name.removesuffix(".mp3"),
            "description": "Mô tả tập",
            "file_size": 250_000,
            "duration_sec": 600,
            "duration_str": "10:00",
            "pub_date": "Mon, 07 Dec 2026 02:00:00 +0000",
            "mtime": 1796608800.0,
            "cover_image": None,
        }

    ep_new = _make_ep("Newest_Episode.mp3")
    ep_old = _make_ep("Pruned_Old_Episode.mp3")
    cloud_calls: list[tuple[list[dict], list[dict], Path]] = []

    monkeypatch.setattr(podcast_rss, "PODCASTS_DIR", tmp_path)
    monkeypatch.setattr(podcast_rss, "scan_podcast_episodes", lambda *_a, **_kw: [ep_new, ep_old])
    monkeypatch.setattr(podcast_cloud, "r2_enabled", lambda: True)
    monkeypatch.setattr(podcast_cloud, "select_within_budget", lambda eps: ([ep_new], [ep_old]))
    monkeypatch.setattr(
        podcast_cloud,
        "cloud_sync",
        lambda all_eps, kept_eps, out_file: cloud_calls.append((all_eps, kept_eps, out_file)),
    )

    out_path = podcast_rss.update_podcast_feed(base_url="https://podcast.example.com")

    assert out_path == tmp_path / "feed.xml"
    assert feed_enclosure_filenames(out_path) == {"Newest_Episode.mp3"}
    assert len(cloud_calls) == 1
    assert cloud_calls[0] == ([ep_new, ep_old], [ep_new], tmp_path / "feed.xml")


def test_daily_podcast_sync_loop_scan_error_preserves_old_filenames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    kept_name = "Existing_Episode.mp3"
    feed_path = _write_feed_xml(
        tmp_path / "feed.xml",
        [f"https://podcast.example.com/audio/{kept_name}"],
    )
    regen_calls: list[int] = []

    def _raise_scan_err(*_a, **_kw):
        raise OSError("disk temporarily unavailable")

    with _load_bot_class() as (bot_mod, bot_cls):
        bot = bot_cls.__new__(bot_cls)
        bot.running = True
        # Đặt giờ trùng full-sync hàng ngày để kiểm tra khi regen vẫn chạy,
        # old_filenames đã đọc trước đó không bị mất bởi lỗi quét.
        bot.settings = {"podcast_sync": {"enabled": True, "hour": 6}}
        bot.default_chat_id = 12345
        bot.default_topic_id = None

        sent: list[str] = []
        bot.send_message = lambda _chat, text, **_kw: sent.append(text)

        class FakeDateTime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 7, 9, 0, 0)

        monkeypatch.setattr(dt, "datetime", FakeDateTime)
        monkeypatch.setattr(podcast_rss, "PODCASTS_DIR", tmp_path)
        monkeypatch.setattr(podcast_rss, "feed_eligible_filenames", _raise_scan_err)
        monkeypatch.setattr(
            podcast_rss,
            "update_podcast_feed",
            lambda *_a, **_kw: (regen_calls.append(1), feed_path)[1],
        )
        monkeypatch.setattr(bot_mod.time, "sleep", lambda _s: setattr(bot, "running", False))

        bot.daily_podcast_sync_loop()

    captured = capsys.readouterr()
    assert "⚠️ Lỗi quét tập podcast" in captured.out
    assert len(regen_calls) == 1
    assert sent == []
