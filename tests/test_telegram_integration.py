import concurrent.futures
import contextlib
import io
import importlib
import os
import sys
import tempfile
import threading
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from ebook_translator.job_store import DeliveryState, JobStatus, SQLiteJobStore, SQLiteResourceLock


_MISSING = object()


def _stub_module(name: str, **attributes: object) -> types.ModuleType:
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


@contextmanager
def _scoped_module_stubs(stubs: dict[str, types.ModuleType]):
    previous_modules = {name: sys.modules.get(name, _MISSING) for name in stubs}
    previous_parent_attributes = {}
    for name in stubs:
        parent_name, separator, child_name = name.rpartition(".")
        if not separator:
            continue
        parent = sys.modules.get(parent_name)
        previous_parent_attributes[(parent_name, child_name)] = (
            parent,
            getattr(parent, child_name, _MISSING) if parent is not None else _MISSING,
        )

    sys.modules.update(stubs)
    try:
        yield
    finally:
        for name, previous in previous_modules.items():
            if previous is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous

        for (parent_name, child_name), (previous_parent, previous_attribute) in (
            previous_parent_attributes.items()
        ):
            parent = previous_parent or sys.modules.get(parent_name)
            if parent is None:
                continue
            if previous_attribute is _MISSING:
                if hasattr(parent, child_name):
                    delattr(parent, child_name)
            else:
                setattr(parent, child_name, previous_attribute)


def _load_bot_module():
    """Import the bot class without importing optional production backends."""

    requests = types.ModuleType("requests")
    requests.RequestException = type("RequestException", (Exception,), {})
    requests.get = lambda *args, **kwargs: None
    requests.post = lambda *args, **kwargs: None
    stubs = {
        "requests": requests,
        "ebook_translator.core.article": _stub_module(
            "ebook_translator.core.article",
            ArticleContent=object,
            TranslatedArticle=object,
            fetch_and_parse_article=lambda *args, **kwargs: None,
            generate_article_audio=lambda *args, **kwargs: None,
            translate_article=lambda *args, **kwargs: None,
        ),
        "ebook_translator.core.llm": _stub_module(
            "ebook_translator.core.llm",
            LLMClient=object,
            ANTIGRAVITY_DEFAULT_MODEL="gemini-4-neon-medium",
        ),
        "ebook_translator.core.tags": _stub_module(
            "ebook_translator.core.tags",
            format_tags=lambda *args, **kwargs: "",
            generate_topic_tags=lambda *args, **kwargs: [],
        ),
        "ebook_translator.core.sponsorblock": _stub_module(
            "ebook_translator.core.sponsorblock",
            ALL_CATEGORIES=[],
            CATEGORY_LABELS_VI={},
            DEFAULT_CATEGORIES=[],
        ),
        "ebook_translator.core.youtube": _stub_module(
            "ebook_translator.core.youtube",
            compact_chapter_spec=lambda *args, **kwargs: "",
            extract_time_from_url=lambda *args, **kwargs: None,
            format_time_str=lambda *args, **kwargs: "",
            get_youtube_chapters=lambda *args, **kwargs: [],
            is_youtube_url=lambda *args, **kwargs: False,
            parse_chapter_spec=lambda *args, **kwargs: [],
            youtube_to_article=lambda *args, **kwargs: None,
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
            call_tts=lambda *args, **kwargs: None,
            call_vieneu_tts=lambda *args, **kwargs: None,
            call_zerotts_tts=lambda *args, **kwargs: None,
            create_podcast_for_book=lambda *args, **kwargs: None,
            generate_podcast_script=lambda *args, **kwargs: None,
            generate_critique_section=lambda *args, **kwargs: None,
            build_full_podcast_turns=lambda *args, **kwargs: None,
            cast_notes_lines=lambda *args, **kwargs: [],
            render_full_podcast_episodes=lambda *args, **kwargs: None,
            get_reader_name=lambda *args, **kwargs: "",
            load_env=lambda *args, **kwargs: {},
            resolve_voice_code=lambda *args, **kwargs: None,
        ),
        "ebook_translator.core.speakers": _stub_module(
            "ebook_translator.core.speakers",
            detect_speakers=lambda *args, **kwargs: [],
            detect_video_speakers=lambda *args, **kwargs: [],
            video_info_for=lambda *args, **kwargs: {},
        ),
        "ebook_translator.core.tts": _stub_module(
            "ebook_translator.core.tts",
            assign_overflow_voices=lambda turns, voice_map, **kwargs: voice_map,
            pick_voices_for_cast=lambda *args, **kwargs: [],
            describe_cast=lambda *args, **kwargs: "",
            list_voices_by_gender=lambda *args, **kwargs: [],
            voice_gender=lambda *args, **kwargs: "",
            ensure_under_telegram_limit=lambda *args, **kwargs: None,
            estimate_duration_sec=lambda *args, **kwargs: 0,
            podcast_bitrate_kbps=lambda *args, **kwargs: 96,
            VBEE_POPULAR_VOICES={"hn_female_maiphuong_vdts_48k-fhg": "HN - Mai Phương (Nữ Bắc, nhẹ nhàng)"},
            DEFAULT_FALLBACK_VOICE_ZEROTTS="maichi",
            DEFAULT_FALLBACK_VOICE_VIENEU="Minh Quân",
            DEFAULT_FALLBACK_VOICE_VBEE="hn_female_maiphuong_vdts_48k-fhg",
            audio_qa=lambda *args, **kwargs: {"ok": True, "problems": []},
            format_audio_qa=lambda *args, **kwargs: "",
        ),
        "send_weekly_recommendations": _stub_module(
            "send_weekly_recommendations", build_recommendations_keyboard=lambda *args, **kwargs: {}
        ),
    }

    previous_bot_module = sys.modules.pop("telegram_inbound_bot", _MISSING)
    try:
        with _scoped_module_stubs(stubs):
            return importlib.import_module("telegram_inbound_bot")
    finally:
        if previous_bot_module is _MISSING:
            sys.modules.pop("telegram_inbound_bot", None)
        else:
            sys.modules["telegram_inbound_bot"] = previous_bot_module


bot_module = _load_bot_module()
TelegramBookBot = bot_module.TelegramBookBot


class _SinglePassStore:
    """Stop the real worker after one claim without changing job-store code."""

    def __init__(self, store: SQLiteJobStore, bot: object) -> None:
        self._store = store
        self._bot = bot
        self._claimed = False

    def claim_next(self, **kwargs):
        if self._claimed:
            self._bot.running = False
            return None
        self._claimed = True
        return self._store.claim_next(**kwargs)

    def __getattr__(self, name: str):
        return getattr(self._store, name)


def _bare_bot(store: SQLiteJobStore):
    bot = TelegramBookBot.__new__(TelegramBookBot)
    bot.job_store = store
    bot.running = True
    bot.worker_id = "offline-test-worker"
    bot._current_update_id = None
    bot._current_callback_query_id = None
    bot._job_context = threading.local()
    return bot


class TelegramQueueIntegrationTests(unittest.TestCase):
    def test_duplicate_telegram_source_key_returns_one_durable_job(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "jobs.sqlite"
            store = SQLiteJobStore(db_path)
            bot = _bare_bot(store)
            bot._current_update_id = 7001
            first = bot._enqueue_job(
                {
                    "type": "summarize_book",
                    "action": "summarize",
                    "chat_id": 12,
                    "msg_id": 34,
                    "file_id": "file-a",
                }
            )
            duplicate = bot._enqueue_job(
                {
                    "type": "summarize_book",
                    "action": "summarize",
                    "chat_id": 12,
                    "msg_id": 34,
                    "file_id": "file-b",
                }
            )
            self.assertEqual(first.id, duplicate.id)
            store.close()

            reopened = SQLiteJobStore(db_path)
            self.assertEqual(len(reopened.list_jobs()), 1)
            self.assertEqual(reopened.get(first.id).payload["file_id"], "file-a")
            reopened.close()

    def test_queued_payload_without_chat_id_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = SQLiteJobStore(Path(temp_dir) / "jobs.sqlite")
            bot = _bare_bot(store)
            with self.assertRaisesRegex(ValueError, "missing chat_id"):
                bot._enqueue_job({"type": "summarize_book"})
            self.assertEqual(store.list_jobs(), [])
            store.close()

    def test_competing_claims_have_exactly_one_winner(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "jobs.sqlite"
            seed = SQLiteJobStore(db_path)
            seed.enqueue("summarize_book", {"chat_id": 12}, "telegram:source:1")
            stores = [SQLiteJobStore(db_path, recover_interrupted=False) for _ in range(2)]
            barrier = threading.Barrier(2)

            def claim(store: SQLiteJobStore):
                barrier.wait()
                return store.claim_next(worker_id="race")

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(claim, stores))

            winners = [result for result in results if result is not None]
            self.assertEqual(len(winners), 1)
            self.assertEqual(winners[0].status, JobStatus.RUNNING)
            for store in stores:
                store.close()
            seed.close()

    def test_startup_recovery_marks_running_jobs_needs_review(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "jobs.sqlite"
            first = SQLiteJobStore(db_path)
            job = first.enqueue("summarize_book", {"chat_id": 12}, "telegram:source:2")
            claimed = first.claim_next()
            self.assertEqual(claimed.id, job.id)
            first.close()

            reopened = SQLiteJobStore(db_path)
            recovered = reopened.get(job.id)
            self.assertEqual(recovered.status, JobStatus.NEEDS_REVIEW)
            self.assertIn("manual review", recovered.last_error)
            reopened.close()

    def test_admin_cancel_refuses_running_job(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = SQLiteJobStore(Path(temp_dir) / "jobs.sqlite")
            job = store.enqueue("summarize_book", {"chat_id": 12}, "telegram:source:3")
            store.claim_next(worker_id="worker")
            bot = _bare_bot(store)
            bot.allowed_users = {42}
            bot.default_chat_id = 999
            replies = []
            bot.send_message = lambda chat_id, text, **kwargs: replies.append(text)

            bot.handle_message(
                {
                    "chat": {"id": 123},
                    "from": {"id": 42},
                    "message_id": 9,
                    "text": f"/cancel {job.id}",
                }
            )

            self.assertEqual(store.get(job.id).status, JobStatus.RUNNING)
            self.assertTrue(replies)
            self.assertIn("Không hủy được", replies[-1])
            store.close()

    def test_unauthorized_admin_commands_do_not_expose_queue_data(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = SQLiteJobStore(Path(temp_dir) / "jobs.sqlite")
            job = store.enqueue("secret_job", {"chat_id": 12, "secret": "payload"}, "telegram:secret")
            bot = _bare_bot(store)
            bot.allowed_users = {42}
            bot.default_chat_id = 999
            replies = []
            bot.send_message = lambda chat_id, text, **kwargs: replies.append(text)

            for command in ("/jobs", f"/job {job.id}", f"/retry {job.id}", f"/cancel {job.id}"):
                bot.handle_message({"chat": {"id": 123}, "from": {"id": 7}, "text": command})

            self.assertEqual(len(replies), 4)
            for reply in replies:
                self.assertIn("chưa có quyền", reply)
                self.assertNotIn(job.id, reply)
                self.assertNotIn("secret_job", reply)
                self.assertNotIn("payload", reply)
            store.close()

    def test_unauthorized_user_commands_are_gated(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = SQLiteJobStore(Path(temp_dir) / "jobs.sqlite")
            bot = _bare_bot(store)
            bot.allowed_users = {42}
            bot.default_chat_id = 999
            replies = []
            bot.send_message = lambda chat_id, text, **kwargs: replies.append(text)

            for command in ("/ask điều gì?", "/quick sach", "/library", "/glossary sach"):
                bot.handle_message({"chat": {"id": 123}, "from": {"id": 7}, "text": command})

            self.assertEqual(len(replies), 4)
            for reply in replies:
                self.assertIn("chưa có quyền", reply)
            store.close()

    def test_unhandled_callback_is_answered(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = SQLiteJobStore(Path(temp_dir) / "jobs.sqlite")
            bot = _bare_bot(store)
            bot.allowed_users = {42}
            bot.default_chat_id = 999
            answers = []
            bot.answer_callback_query = lambda qid, text=None, **kw: answers.append((qid, text))
            bot.send_message = lambda *a, **kw: None

            query = {
                "id": "q1",
                "from": {"id": 42},
                "message": {"chat": {"id": 999}, "message_id": 1},
                "data": "totally_unknown_button",
            }
            with contextlib.redirect_stderr(io.StringIO()):
                bot.handle_callback_query(query)
            self.assertEqual(len(answers), 1)
            self.assertEqual(answers[0][0], "q1")
            store.close()

    def test_legacy_engine_button_opens_engine_menu(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = SQLiteJobStore(Path(temp_dir) / "jobs.sqlite")
            bot = _bare_bot(store)
            bot.allowed_users = {42}
            bot.default_chat_id = 999
            bot.settings = {"engine": "zerotts"}
            answers, edits = [], []
            bot.answer_callback_query = lambda qid, text=None, **kw: answers.append(qid)
            bot.edit_message_text = lambda chat_id, msg_id, text, **kw: edits.append(kw)
            bot.send_message = lambda *a, **kw: None

            query = {
                "id": "q2",
                "from": {"id": 42},
                "message": {"chat": {"id": 999}, "message_id": 5},
                "data": "cmd_engine",
            }
            bot.handle_callback_query(query)
            self.assertEqual(answers, ["q2"])
            self.assertEqual(len(edits), 1)
            buttons = [b["callback_data"] for row in edits[0]["reply_markup"]["inline_keyboard"] for b in row]
            self.assertIn("set:engine:zerotts", buttons)
            store.close()

    def _settings_bot(self, store, settings):
        bot = _bare_bot(store)
        bot.allowed_users = {42}
        bot.default_chat_id = 999
        bot.settings = dict(settings)
        bot._save_settings = lambda: None
        return bot

    def test_voice_from_other_engine_switches_engine_with_note(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = SQLiteJobStore(Path(temp_dir) / "jobs.sqlite")
            bot = self._settings_bot(store, {"engine": "zerotts", "voice": "maichi"})
            bot._voices_for_engine = staticmethod(
                lambda e: {"zerotts": {"maichi": "x"}, "vieneu": {"Minh Quân": "y"}, "vbee": {}}[e]
            )
            note = bot._apply_voice_engine(voice="Minh Quân")
            self.assertEqual(bot.settings["engine"], "vieneu")
            self.assertEqual(bot.settings["voice"], "Minh Quân")
            self.assertIn("đã chuyển engine", note)

            # Đổi engine: giọng không hợp lệ → về giọng mặc định của engine mới
            bot._apply_voice_engine(engine="zerotts")
            self.assertEqual(bot.settings["voice"], "maichi")
            store.close()

    def test_set_callback_updates_setting_and_returns_to_hub(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = SQLiteJobStore(Path(temp_dir) / "jobs.sqlite")
            bot = self._settings_bot(store, {"engine": "zerotts", "voice": "maichi", "podcast_speed": 1.15})
            edits, answers = [], []
            bot.answer_callback_query = lambda qid, text=None, **kw: answers.append(text)
            bot.edit_message_text = lambda chat_id, msg_id, text, **kw: edits.append((text, kw))
            query = {
                "id": "q3",
                "from": {"id": 42},
                "message": {"chat": {"id": 999}, "message_id": 9},
                "data": "set:speed:1.2",
            }
            bot.handle_callback_query(query)
            self.assertEqual(bot.settings["podcast_speed"], 1.2)
            self.assertIn("Cài đặt", edits[0][0])
            buttons = [b["callback_data"] for row in edits[0][1]["reply_markup"]["inline_keyboard"] for b in row]
            self.assertIn("nav:voice", buttons)

            query["data"] = "set:model:not-a-model"
            bot.handle_callback_query(query)
            self.assertNotEqual(bot.settings.get("model"), "not-a-model")
            store.close()

    def test_ask_prompt_reply_becomes_ask_command(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = SQLiteJobStore(Path(temp_dir) / "jobs.sqlite")
            bot = self._settings_bot(store, {})
            sent = []
            bot.send_message = lambda chat_id, text, **kw: sent.append(text)
            seen = {}

            class _LLM:
                def __init__(self, model=None):
                    pass

                def complete(self, system, messages, **kw):
                    seen["prompt"] = messages[0]["content"]
                    return "trả lời"

            with patch.object(bot_module, "LLMClient", _LLM, create=True), \
                    patch("ebook_translator.core.llm.LLMClient", _LLM):
                bot.handle_message({
                    "chat": {"id": 999, "type": "supergroup"},
                    "from": {"id": 42},
                    "message_id": 11,
                    "text": "Tác giả nói gì về thói quen dịch chuyển?",
                    "reply_to_message": {"text": "💬 Câu hỏi về sách: Atomic_Habits.epub\nTrả lời tin nhắn này."},
                })
            self.assertIn("thói quen dịch chuyển", seen.get("prompt", ""))
            self.assertTrue(any("trả lời" in t for t in sent))
            store.close()

    def test_job_view_exposes_delivery_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = SQLiteJobStore(Path(temp_dir) / "jobs.sqlite")
            job = store.enqueue("summarize_book", {"chat_id": 12}, "telegram:delivery")
            store.set_delivery_state(job.id, DeliveryState.UNKNOWN)
            bot = _bare_bot(store)
            bot.allowed_users = {42}
            bot.default_chat_id = 999
            replies = []
            bot.send_message = lambda chat_id, text, **kwargs: replies.append(text)

            bot.handle_message({"chat": {"id": 123}, "from": {"id": 42}, "text": f"/job {job.id}"})

            self.assertIn("Delivery: <b>unknown</b>", replies[-1])
            store.close()

    def test_artifact_delivery_marks_sending_then_delivered_but_progress_does_not(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "jobs.sqlite"
            store = SQLiteJobStore(db_path)
            job = store.enqueue("summarize_book", {"chat_id": 12}, "telegram:delivery-2")
            claimed = store.claim_next()
            bot = _bare_bot(store)
            bot.api_url = "https://offline.invalid/bot-token"
            file_path = Path(temp_dir) / "book.epub"
            file_path.write_bytes(b"epub")
            observed = []

            class Response:
                def json(self):
                    return {"ok": True}

            def post(*args, **kwargs):
                if str(args[0]).endswith("sendDocument"):
                    observed.append(store.get(job.id).delivery_state)
                return Response()

            with patch.object(bot_module.requests, "post", post):
                with bot._durable_job_context(claimed):
                    bot.send_message(12, "progress")
                    self.assertEqual(store.get(job.id).delivery_state, DeliveryState.PENDING)
                    self.assertTrue(bot.send_document(12, file_path))

            self.assertEqual(observed, [DeliveryState.SENDING])
            self.assertEqual(store.get(job.id).delivery_state, DeliveryState.DELIVERED)
            store.close()

    def test_request_exception_marks_delivery_unknown_and_blocks_success(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "jobs.sqlite"
            store = SQLiteJobStore(db_path)
            job = store.enqueue("summarize_book", {"chat_id": 12}, "telegram:delivery-3")
            claimed = store.claim_next()
            bot = _bare_bot(store)
            bot.api_url = "https://offline.invalid/bot-token"
            file_path = Path(temp_dir) / "book.epub"
            file_path.write_bytes(b"epub")

            def fail_post(*args, **kwargs):
                raise bot_module.requests.RequestException("timeout")

            with patch.object(bot_module.requests, "post", fail_post):
                with bot._durable_job_context(claimed):
                    self.assertFalse(bot.send_document(12, file_path))

            self.assertEqual(store.get(job.id).delivery_state, DeliveryState.UNKNOWN)
            with self.assertRaises(Exception):
                store.complete(job.id, claim_token=claimed.claim_token)
            store.close()


class TelegramWorkerIntegrationTests(unittest.TestCase):
    def _run_worker_once(self, error: BaseException):
        temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(temp_dir.name) / "jobs.sqlite"
        store = SQLiteJobStore(db_path)
        job = store.enqueue("summarize_book", {"chat_id": 12}, "telegram:worker")
        bot = _bare_bot(store)
        bot.job_store = _SinglePassStore(store, bot)
        processed = []

        def process(_payload):
            processed.append(True)
            raise error

        bot.process_job = process
        with patch.object(bot_module, "JOB_DB_PATH", db_path), patch.object(
            bot_module, "PROCESSING_LOCK_NAME", "offline-processing"
        ):
            bot.worker_loop()
        result = store.get(job.id)
        return temp_dir, store, result, processed

    def test_worker_keeps_permanent_validation_error_failed(self) -> None:
        temp_dir, store, result, processed = self._run_worker_once(ValueError("invalid payload"))
        try:
            self.assertEqual(result.status, JobStatus.FAILED)
            self.assertEqual(processed, [True])
        finally:
            store.close()
            temp_dir.cleanup()

    def test_worker_retries_transient_error(self) -> None:
        temp_dir, store, result, processed = self._run_worker_once(TimeoutError("upstream timeout"))
        try:
            self.assertEqual(result.status, JobStatus.RETRY)
            self.assertEqual(processed, [True])
        finally:
            store.close()
            temp_dir.cleanup()

    def test_processing_lock_contention_is_observable_and_skips_work(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "jobs.sqlite"
            store = SQLiteJobStore(db_path)
            job = store.enqueue("summarize_book", {"chat_id": 12}, "telegram:lock")
            holder = SQLiteResourceLock(db_path, "offline-processing", lease_seconds=60)
            self.assertTrue(holder.acquire())
            bot = _bare_bot(store)
            bot.job_store = _SinglePassStore(store, bot)
            processed = []
            bot.process_job = lambda _payload: processed.append(True)

            try:
                with patch.object(bot_module, "JOB_DB_PATH", db_path), patch.object(
                    bot_module, "PROCESSING_LOCK_NAME", "offline-processing"
                ):
                    bot.worker_loop()
                result = store.get(job.id)
                self.assertEqual(result.status, JobStatus.RETRY)
                self.assertIn("processing lock unavailable", result.last_error)
                self.assertEqual(processed, [])
            finally:
                holder.close()
                store.close()


class TelegramOffsetTests(unittest.TestCase):
    def test_offset_replaces_file_atomically_in_same_temp_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            offset_path = Path(temp_dir) / "nested" / ".telegram_offset"
            observed = []
            real_replace = os.replace

            def replace(source, target):
                observed.append((Path(source), Path(target)))
                real_replace(source, target)

            bot = TelegramBookBot.__new__(TelegramBookBot)
            with patch.object(bot_module, "TELEGRAM_OFFSET_PATH", offset_path), patch.object(
                bot_module.os, "replace", replace
            ):
                bot._save_telegram_offset(123)

            self.assertEqual(offset_path.read_text(encoding="utf-8"), "123")
            self.assertEqual(len(observed), 1)
            source, target = observed[0]
            self.assertEqual(target, offset_path)
            self.assertEqual(source.parent, target.parent)
            self.assertTrue(source.name.endswith(".tmp"))
            self.assertFalse(source.exists())

    def test_offset_save_failure_does_not_advance_memory(self) -> None:
        bot = TelegramBookBot.__new__(TelegramBookBot)
        bot.offset = 10
        bot._current_update_id = None
        bot._current_callback_query_id = None
        bot.handle_message = lambda _message: None
        with patch.object(bot, "_save_telegram_offset", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                bot._process_update({"update_id": 10, "message": {}})
        self.assertEqual(bot.offset, 10)

    def test_handler_failure_does_not_save_or_advance_offset(self) -> None:
        bot = TelegramBookBot.__new__(TelegramBookBot)
        bot.offset = 20
        bot._current_update_id = None
        bot._current_callback_query_id = None
        bot.handle_message = lambda _message: (_ for _ in ()).throw(RuntimeError("enqueue failed"))
        with patch.object(bot, "_save_telegram_offset") as save:
            with self.assertRaisesRegex(RuntimeError, "enqueue failed"):
                bot._process_update({"update_id": 20, "message": {"message_id": 1}})
        save.assert_not_called()
        self.assertEqual(bot.offset, 20)

    def test_bot_acquires_instance_lock_before_recovery(self) -> None:
        events = []

        class Lock:
            def acquire(self):
                events.append("acquire")
                return True

            def close(self):
                events.append("close")

        class Store:
            def recover_interrupted(self):
                events.append("recover")
                return 0

            def close(self):
                events.append("store-close")

        bot = TelegramBookBot.__new__(TelegramBookBot)
        bot.instance_lock = Lock()
        bot.job_store = Store()
        bot._run_locked = lambda: events.append("run")
        bot.run()
        self.assertLess(events.index("acquire"), events.index("recover"))


if __name__ == "__main__":
    unittest.main()


class CastConfirmationTests(unittest.TestCase):
    def _cast(self):
        return {
            "title_vi": "Ra mắt <dots>",
            "source": "audio",
            "engine": "zerotts",
            "speakers": [
                {"id": "S1", "name": "Mark", "gender": "male", "role": "host"},
                {"id": "S2", "name": "Priscilla", "gender": "female", "role": "guest"},
                {"id": "S3", "name": "Trợ lý AI", "gender": "female", "role": "guest"},
                {"id": "S4", "name": "Khán giả", "gender": "unknown", "role": "guest"},
            ],
            "talk_share": {"S1": 0.5, "S2": 0.4, "S3": 0.07, "S4": 0.03},
            "voice_measured": ["S1", "S2"],
            "samples": {"S1": "Chào mừng mọi người đến với Connect năm nay, một năm thật sự rất đặc biệt"},
            "voice_map": {"S1": "giahuy", "S2": "baotrang", "S3": "kimoanh", "S4": "quangminh", "HOST": "maichi"},
            "est_minutes": 3,
            "n_episodes": 1,
            "host_reader": "Mai Chi",
            "dropped_backchannels": 2,
        }

    def test_summary_shows_share_sample_and_groups_minor_speakers(self) -> None:
        bot = TelegramBookBot.__new__(TelegramBookBot)
        text = bot._cast_summary_text(self._cast())
        self.assertIn("nghe giọng thật", text)
        self.assertIn("50% thời lượng", text)
        self.assertIn("theo giọng", text)
        self.assertIn("AI đoán", text)            # S3 không đo được giọng
        self.assertIn("1 vai phụ", text)          # S4 < 5%
        self.assertIn("Ra mắt &lt;dots&gt;", text)
        self.assertIn("Đã bỏ 2 câu đệm", text)
        self.assertIn("…", text)                  # câu mẫu dài bị cắt

    def test_keyboard_skips_minor_speakers(self) -> None:
        bot = TelegramBookBot.__new__(TelegramBookBot)
        rows = bot._cast_keyboard("tok", self._cast())["inline_keyboard"]
        data = [r[0]["callback_data"] for r in rows]
        self.assertEqual(data, ["cast_v:tok_S1", "cast_v:tok_S2", "cast_v:tok_S3", "cast_go:tok", "cast_x:tok"])
