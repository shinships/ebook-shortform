#!/usr/bin/env python3
"""make_yt_full_podcast.py — Tạo Podcast Đầy Đủ + Phản Biện (đa giọng) từ video YouTube.

Quy trình:
1. Trích xuất phụ đề theo chapter chỉ định (loại bỏ chapter quảng cáo/sponsors).
2. Tự động nhận diện các nhân vật/lượt nói (detect_speakers).
3. Dịch từng lượt thoại sang tiếng Việt (translate_turns), bảo toàn ranh giới đối thoại.
4. Dựng kịch bản tập kèm lời dẫn Host và chương phản biện chuyên sâu cuối tập (build_full_podcast_turns).
5. Render audio đa giọng với VieNeu (hoặc ZeroTTS/Vbee) 48kHz (render_full_podcast_episodes).
6. Tải thumbnail tạo cover vuông 1400x1400 và nhúng ID3 tag.
7. Cập nhật Apple Podcasts RSS feed và gửi file hoàn chỉnh qua Telegram.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR / "src"))
sys.path.insert(0, str(PROJECT_DIR / "scripts"))

from ebook_translator.core.youtube import (
    youtube_to_article,
    generate_youtube_podcast_cover,
)
from ebook_translator.core.speakers import detect_video_speakers, video_info_for
from ebook_translator.core.article import translate_turns, translate_video_title
from ebook_translator.core.llm import LLMClient
from ebook_translator.core.tts import (
    load_env,
    assign_overflow_voices,
    pick_voices_for_cast,
    resolve_voice_code,
    get_reader_name,
    voice_gender,
    ensure_under_telegram_limit,
    describe_cast,
    estimate_duration_sec,
    podcast_bitrate_kbps,
)
from ebook_translator.core.podcast_rss import embed_cover_to_mp3, update_podcast_feed
from ebook_translator.core.episode_naming import (
    build_episode_display_title,
    build_episode_file_stem,
)
from generate_podcast import build_full_podcast_turns, cast_notes_lines, render_full_podcast_episodes
from send_to_telegram import send_document

ENV_PATH = PROJECT_DIR / ".env"
PODCASTS_DIR = PROJECT_DIR / "output" / "podcasts"
PROCESSING_DIR = PROJECT_DIR / "processing"


def _setup_aicoworker_env_if_available() -> None:
    """Tự động lấy AICoworker proxy key từ Keychain nếu chưa được set trong env."""
    if "AICOWORKER_LLM_API_KEY" not in os.environ:
        try:
            res = subprocess.run(
                [
                    "/usr/bin/security",
                    "find-generic-password",
                    "-a",
                    "ebook-shortform",
                    "-s",
                    "aicoworker-llm-proxy",
                    "-w",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            key = res.stdout.strip()
            if key:
                os.environ["AICOWORKER_LLM_API_KEY"] = key
                os.environ.setdefault("LLM_PROVIDER", "aicoworker")
                os.environ.setdefault("LLM_MODEL", "gemini-3.8-flash-tiered")
                os.environ.setdefault("AICOWORKER_LLM_BASE_URL", "http://127.0.0.1:23334/v1")
                print("🔑 [LLM] Đã kích hoạt AICoworker proxy từ Keychain.")
        except Exception:
            pass


def _checkpoint_matches(path: Path, plan) -> bool:
    """Bản dịch đã lưu chỉ dùng lại được khi dịch theo đúng phân vai hiện tại."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    ids = {sp.id for sp in plan.speakers}
    turn_ids = {t[0] for t in data.get("turns", [])}
    if data.get("n_source_turns") is not None:
        return data["n_source_turns"] == len(plan.turns) and data.get("plan_source") == plan.source
    return bool(turn_ids) and turn_ids <= ids and len(data.get("turns", [])) == len(plan.turns)


def build_voice_map(
    plan,
    engine: str,
    narrator_voice: str | None = None,
    host_voice: str | None = None,
    guest_voice: str | None = None,
    speaker_voice: str | None = None,
) -> dict[str, str]:
    """Dàn giọng: giọng dẫn (HOST) khác mọi giọng nội dung; flag CLI là chỉ định thủ công.

    --speaker-voice "S1=Adam,S2=Minh Quân" thắng tất cả; --host-voice gán cho vai
    người dẫn, --guest-voice cho khách mời nói nhiều nhất; phần còn lại chọn tự
    động theo giới tính (người nói nhiều nhận giọng riêng trước).
    """
    narrator = resolve_voice_code(narrator_voice, engine=engine)
    overrides: dict[str, str] = {}
    for item in (speaker_voice or "").split(","):
        if "=" in item:
            sid, v = item.split("=", 1)
            overrides[sid.strip()] = v.strip()
    share = plan.talk_share
    by_share = sorted(plan.speakers, key=lambda sp: -share.get(sp.id, 0.0))
    host_sp = next((sp for sp in by_share if sp.role == "host"), None)
    guest_sp = next((sp for sp in by_share if sp.role != "host"), None)
    if host_voice and host_sp and host_sp.id not in overrides:
        overrides[host_sp.id] = host_voice
    if guest_voice and guest_sp and guest_sp.id not in overrides:
        overrides[guest_sp.id] = guest_voice
    if narrator in {resolve_voice_code(v, engine=engine) for v in overrides.values()}:
        print("   ⚠️ Giọng dẫn trùng giọng một vai trong video — người nghe sẽ khó phân biệt lời dẫn.")

    roster = plan.gender_roster(default_gender=voice_gender(narrator, engine) or "male")
    voice_map = pick_voices_for_cast(roster, engine=engine, host_voice=narrator, overrides=overrides or None)
    voice_map = assign_overflow_voices(plan.turns, voice_map, engine=engine, reserved={narrator})
    voice_map["HOST"] = narrator
    return voice_map


def print_cast_table(plan, voice_map: dict[str, str], engine: str, vi_turns=None) -> None:
    """Bảng dàn vai cho --dry-run / log: tên, giới tính, % thời lượng, giọng, câu mẫu."""
    share = plan.talk_share
    src_samples: dict[str, str] = {}
    for sid, text in plan.turns:
        src_samples.setdefault(sid, text)
    vi_samples: dict[str, str] = {}
    for sid, text in vi_turns or []:
        vi_samples.setdefault(sid, text)
    print(f"   🗣️ Phân vai qua '{plan.source}': {len(plan.speakers)} người nói, {len(plan.turns)} lượt"
          + (f", bỏ {plan.dropped_backchannels} câu đệm" if plan.dropped_backchannels else ""))
    for sp in sorted(plan.speakers, key=lambda x: -share.get(x.id, 0.0)):
        how = "đo từ giọng" if sp.id in plan.voice_measured else "AI đoán"
        voice = voice_map.get(sp.id, "")
        print(f"      • [{sp.id}] {sp.name} — {sp.gender} ({how}), {sp.role}, "
              f"{share.get(sp.id, 0):.0%} → giọng {get_reader_name(voice, engine)}")
        print(f"          EN: {src_samples.get(sp.id, '')[:110]}")
        if sp.id in vi_samples:
            print(f"          VI: {vi_samples[sp.id][:110]}")
    print(f"      • [HOST] lời dẫn & phản biện → giọng {get_reader_name(voice_map.get('HOST', ''), engine)}")


def run_full_podcast(
    url: str,
    chapter_spec: str,
    host_voice: str | None = None,
    guest_voice: str | None = None,
    narrator_voice: str | None = None,
    huberman_voice: str | None = None,
    speaker_voice: str | None = None,
    part_name: str | None = None,
    engine: str = "vieneu",
    speed: float = 1.15,
    bitrate_kbps: int | None = None,
    model: str = "gemini-3.8-flash-tiered",
    add_critique: bool = True,
    send_telegram: bool = True,
    cached_turns_file: str | None = None,
    output_part_only: bool = False,
    dry_run: bool = False,
) -> list[Path]:
    PODCASTS_DIR.mkdir(parents=True, exist_ok=True)
    PROCESSING_DIR.mkdir(parents=True, exist_ok=True)

    _setup_aicoworker_env_if_available()
    env = load_env(ENV_PATH)
    llm = LLMClient(model=model)

    print(f"\n========================================================")
    print(f"🎬 KHỞI ĐỘNG DÂY CHUYỀN PODCAST ĐẦY ĐỦ + PHẢN BIỆN")
    print(f"🔗 Video: {url}")
    print(f"📑 Chapters: {chapter_spec} {f'({part_name})' if part_name else ''}")
    bitrate_kbps = bitrate_kbps or podcast_bitrate_kbps()
    print(f"🎙️ Engine: {engine} | Tốc độ: {speed}x | Bitrate: {bitrate_kbps}kbps")
    # --huberman-voice cũ: giữ để lệnh đang dùng không hỏng, nay là giọng khách mời chính.
    guest_voice = guest_voice or huberman_voice
    print(f"👤 Host: {host_voice or 'tự chọn'} | 🗣️ Khách mời: {guest_voice or 'tự chọn'}")
    print(f"========================================================\n")

    # 1. Trích xuất phụ đề
    print(f"📺 [1/6] Đang trích xuất phụ đề các chương ({chapter_spec})...")
    article = youtube_to_article(
        url,
        chapter=chapter_spec,
        skip_sponsors=True,
    )
    if not article or not article.text:
        sys.exit("❌ Không trích xuất được phụ đề từ YouTube.")

    print(f"   ✅ Đã lấy phụ đề: {len(article.text)} ký tự, ~{article.word_count} từ")
    if article.sponsor_note:
        print(f"   🚫 Đã cắt: {article.sponsor_note}")

    video_info = video_info_for(article)

    # 2. Phân vai người nói: nhận giọng thật từ audio, lỗi thì đoán từ chữ
    print(f"\n👥 [2/6] Đang nhận diện các nhân vật và lượt nói...")
    plan = detect_video_speakers(article, llm=llm)

    # Khắc phục lỗi LLM đặt trùng tên cho cả 2 người nói
    if len(plan.speakers) == 2 and plan.speakers[0].name.strip().lower() == plan.speakers[1].name.strip().lower():
        host_sp = next((s for s in plan.speakers if s.role == "host"), plan.speakers[0])
        guest_sp = next((s for s in plan.speakers if s != host_sp), plan.speakers[1])
        host_sp.name = article.author or "Người dẫn"
        print(f"   🔧 Đã chuẩn hóa lại danh tính: Host={host_sp.name}, Guest={guest_sp.name}")

    voice_map = build_voice_map(
        plan, engine, narrator_voice=narrator_voice, host_voice=host_voice,
        guest_voice=guest_voice, speaker_voice=speaker_voice,
    )
    host_voice_choice = voice_map["HOST"]
    print(f"   🎭 Dàn giọng: {describe_cast(voice_map, engine)}")

    # 3. Dịch thuật theo lượt (hoặc dùng cache nếu có)
    vi_turns: list[tuple[str, str]] = []
    checkpoint_slug = chapter_spec.replace(",", "_").replace("-", "_")
    checkpoint_path = PROCESSING_DIR / f"{article.safe_stem}_{checkpoint_slug}_turns.json"

    if cached_turns_file and Path(cached_turns_file).exists():
        print(f"\n📝 [3/6] Sử dụng bản dịch lượt thoại có sẵn từ: {cached_turns_file}")
        data = json.loads(Path(cached_turns_file).read_text(encoding="utf-8"))
        vi_turns = [tuple(t) for t in data["turns"]]
        title_vi = data.get("title_vi", "")
    elif checkpoint_path.exists() and _checkpoint_matches(checkpoint_path, plan):
        print(f"\n📝 [3/6] Phát hiện bản dịch checkpoint có sẵn: {checkpoint_path}")
        data = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        vi_turns = [tuple(t) for t in data["turns"]]
        title_vi = data.get("title_vi", "")
    else:
        if checkpoint_path.exists():
            print(f"\n♻️ Checkpoint {checkpoint_path.name} được dịch theo phân vai cũ — dịch lại.")
        print(f"\n🧠 [3/6] Đang dịch {len(plan.turns)} lượt thoại sang tiếng Việt...")
        vi_turns = translate_turns(
            plan.turns,
            llm=llm,
            title=article.title,
            author=article.author,
            speakers=plan.speakers,
        )
        if not vi_turns:
            sys.exit("❌ Bản dịch rỗng.")

        # Dịch tiêu đề
        raw_title_vi = translate_video_title(article.video_title or article.title, llm)

        part_suffix = f" — {part_name}" if part_name else (f" (Chương {chapter_spec})" if chapter_spec else "")
        title_vi = f"{raw_title_vi}{part_suffix}"
        checkpoint_path.write_text(
            json.dumps({
                "title_vi": title_vi,
                "turns": vi_turns,
                "plan_source": plan.source,
                "speaker_ids": [sp.id for sp in plan.speakers],
                "n_source_turns": len(plan.turns),
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"   💾 Đã lưu checkpoint bản dịch tại: {checkpoint_path}")

    total_vi_chars = sum(len(t) for _, t in vi_turns)
    print(f"   ✅ Bản dịch hoàn tất: {len(vi_turns)} lượt nói, {total_vi_chars} ký tự")
    print(f"   🏷️ Tiêu đề tiếng Việt: {title_vi}")

    if dry_run:
        print(f"\n🧪 [dry-run] Dàn vai và bản dịch mẫu (không TTS):")
        print_cast_table(plan, voice_map, engine, vi_turns)
        return []

    # Cập nhật lại speaker plan với lượt dịch (mốc thời gian chỉ dùng được khi khớp 1-1)
    turn_times = plan.turn_times if len(plan.turn_times) == len(vi_turns) else None
    plan.turns = vi_turns

    # Tên file & tiêu đề hiển thị định danh chuẩn theo video và phân đoạn.
    # Quy ước ngắn gọn, tiếng Anh (chốt): "ch" thay cho chapter/chương,
    # "p1" thay cho "phần 1", vd "I Did It 8 Times - ch1-7 - p1" /
    # "I_Did_It_8_Times_ch1-7_p1.mp3".
    vtitle = article.video_title or article.title
    video_stem = build_episode_file_stem(vtitle, chapter_spec, part_name, include_chapter=not output_part_only)

    # 4. Dựng kịch bản tập & Viết chương phản biện
    print(f"\n📚 [4/6] Đang biên soạn kịch bản tập và chương phản biện mở rộng...")
    host_reader_name = get_reader_name(host_voice_choice, engine)
    chapter_marks: list[dict[int, str]] = []
    episodes = build_full_podcast_turns(
        vi_turns=vi_turns,
        title_vi=title_vi,
        reader_name=host_reader_name,
        speaker_plan=plan,
        video_info=video_info,
        engine=engine,
        speed=speed,
        bitrate_kbps=bitrate_kbps,
        llm=llm,
        add_critique=add_critique,
        turn_times=turn_times,
        video_chapters=article.video_chapters,
        chapter_marks=chapter_marks,
    )

    if not episodes:
        sys.exit("❌ Không dựng được kịch bản tập.")

    speakers_display_str = " & ".join(s.name for s in plan.speakers if s.name) or article.author

    print(f"   📦 Đã phân chia thành {len(episodes)} tập nghe cân đối.")
    for i, ep in enumerate(episodes, 1):
        episode_count = len(episodes)
        episode_stem = build_episode_file_stem(
            vtitle, chapter_spec, part_name, episode_index=i, episode_count=episode_count,
            include_chapter=not output_part_only,
        )
        episode_title = build_episode_display_title(
            vtitle, chapter_spec, part_name, episode_index=i, episode_count=episode_count,
            include_chapter=not output_part_only,
        )
        script_file = PODCASTS_DIR / f"{episode_stem}_script.txt"
        script_file.write_text("\n\n".join(f"[{sid}] {text}" for sid, text in ep), encoding="utf-8")

        # Tạo file markdown companion để feed RSS hiển thị trọn vẹn tiêu đề tập
        md_file = PODCASTS_DIR / f"{episode_stem}.md"
        md_content = (
            f"# {episode_title}\n\n"
            f"**🎬 Video gốc:** [{vtitle}]({url})\n"
            f"**👤 Diễn giả:** {speakers_display_str}\n"
            f"**🎧 Định dạng:** Podcast Đầy Đủ Đa Giọng ({describe_cast(voice_map, engine)})\n"
        )
        md_file.write_text(md_content, encoding="utf-8")

        ep_chars = sum(len(t) for _, t in ep)
        est_min = estimate_duration_sec("x" * ep_chars, engine, speed) / 60
        print(f"      • Tập {i}/{len(episodes)}: {len(ep)} lượt, {ep_chars} ký tự (~{est_min:.1f} phút) -> {script_file.name}")

    # 5. Render audio đa giọng
    print(f"\n🎙️ [5/6] Bắt đầu tổng hợp âm thanh đa giọng với {engine} 48kHz...")
    base_output = PODCASTS_DIR / f"{video_stem}.mp3"
    paths = render_full_podcast_episodes(
        episodes=episodes,
        base_output=base_output,
        voice_map=voice_map,
        engine=engine,
        speed=speed,
        bitrate=f"{bitrate_kbps}k",
        chapter_marks=chapter_marks,
        cast_notes=cast_notes_lines(plan, voice_map, engine),
    )

    if not paths:
        sys.exit("❌ Render thất bại, không có file audio nào được tạo.")

    # 6. Ảnh bìa, RSS & Telegram
    print(f"\n🎨 [6/6] Hoàn thiện đóng gói, Cover Artwork và gửi Telegram...")
    ep_covers_dir = PODCASTS_DIR / "episode_covers"
    ep_covers_dir.mkdir(parents=True, exist_ok=True)
    cover_path = ep_covers_dir / f"{video_stem}.jpg"
    try:
        if not cover_path.exists():
            generate_youtube_podcast_cover(url, cover_path)
        if cover_path.exists():
            for pth in paths:
                embed_cover_to_mp3(pth, cover_path)
                ensure_under_telegram_limit(pth)
            print(f"   🖼️ Đã tạo và nhúng cover vuông 1400x1400 vào tất cả các tập.")
    except Exception as e:
        print(f"   ⚠️ Lỗi khi xử lý cover: {e}")

    try:
        update_podcast_feed()
        print(f"   📡 Đã đồng bộ và cập nhật RSS feed cho Apple Podcasts.")
    except Exception as e:
        print(f"   ⚠️ Lỗi cập nhật podcast RSS: {e}")

    # Gửi Telegram nếu được bật
    bot_token = env.get("TELEGRAM_BOT_TOKEN")
    chat_id = env.get("TELEGRAM_CHAT_ID")
    topic_id = env.get("TELEGRAM_TOPIC_ID")

    if send_telegram and bot_token and chat_id:
        print(f"\n📢 Đang gửi {len(paths)} tập Podcast sang Telegram...")
        engine_label = {"zerotts": "ZeroTTS", "vieneu": "VieNeu"}.get(engine, "Vbee")

        tags_list = ["#podcast", "#daydu", "#phanbien"]
        for s in plan.speakers:
            clean_tag = re.sub(r"[^\w]", "", s.name.lower())
            if clean_tag:
                tags_list.append(f"#{clean_tag}")
        tags_str = " ".join(dict.fromkeys(tags_list))

        for i, pth in enumerate(paths, 1):
            episode_title = build_episode_display_title(
                vtitle, chapter_spec, part_name, episode_index=i, episode_count=len(paths),
                include_chapter=not output_part_only,
            )
            size_mb = pth.stat().st_size / (1024 * 1024)
            caption = "\n".join([
                f"🎧 <b>{episode_title}</b>",
                f"🎬 <b>Video gốc:</b> <i>{article.video_title or article.title}</i>",
                f"👤 <b>Diễn giả:</b> {speakers_display_str}",
                f"🎭 <b>Dàn giọng:</b> {describe_cast(voice_map, engine)}",
                f"🎙️ {engine_label} 48kHz ({speed}x) • {size_mb:.1f} MB",
                f"💡 <i>Toàn văn đối thoại nguyên bản + Lời dẫn & Phản biện mở rộng ở cuối tập.</i>",
                tags_str,
            ])
            success = send_document(
                bot_token=bot_token,
                chat_id=chat_id,
                file_path=pth,
                topic_id=topic_id,
                caption=caption,
                title=episode_title,
                performer=f"{speakers_display_str} • {host_reader_name}",
            )
            if success:
                print(f"   ✅ Đã gửi Tập {i}/{len(paths)} sang Telegram!")
            else:
                print(f"   ❌ Gửi Tập {i}/{len(paths)} sang Telegram thất bại.")

    print(f"\n🎉 HOÀN TẤT TOÀN BỘ ẤN BẢN PODCAST!")
    for pth in paths:
        print(f"   • MP3: {pth}")
    return paths


def main():
    parser = argparse.ArgumentParser(description="Tạo Podcast Đầy Đủ Đa Giọng từ YouTube")
    parser.add_argument("--url", default="https://www.youtube.com/watch?v=8son5OkbC90", help="URL YouTube")
    parser.add_argument("--chapter", default="13-19", help="Dải chapter (ví dụ: 13-19)")
    parser.add_argument("--output-part-only", action="store_true", help="Tên output chỉ gồm title + pN, bỏ hậu tố chapter")
    parser.add_argument("--part-name", default="Phần 2 (01:42:45 - Hết)", help="Tên phân đoạn hoặc phần (ví dụ: 'Phần 2')")
    parser.add_argument("--host-voice", default=None, help="Giọng cho vai người dẫn trong video (mặc định: tự chọn theo giới tính)")
    parser.add_argument("--guest-voice", default=None, help="Giọng cho khách mời nói nhiều nhất (mặc định: tự chọn)")
    parser.add_argument("--huberman-voice", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--narrator-voice", default=None, help="Giọng lời dẫn & phản biện (mặc định: giọng mặc định của engine, luôn khác các vai)")
    parser.add_argument("--speaker-voice", help="Chỉ định trực tiếp từng vai (ví dụ: 'S1=Adam,S2=Minh Quân')")
    parser.add_argument("--engine", default="vieneu", choices=["vieneu", "zerotts", "vbee"], help="TTS Engine")
    parser.add_argument("--speed", type=float, default=1.15, help="Tốc độ đọc (Mặc định: 1.15x)")
    parser.add_argument("--bitrate", type=int, default=None, help="Bitrate kbps (Mặc định: PODCAST_BITRATE hoặc 96, mono)")
    parser.add_argument("--model", default="gemini-3.8-flash-tiered", help="Model LLM dịch và biên soạn")
    parser.add_argument("--no-critique", action="store_true", help="Không thêm chương phản biện cuối tập")
    parser.add_argument("--no-telegram", action="store_true", help="Không gửi Telegram")
    parser.add_argument("--cached-turns", help="Đường dẫn file JSON lượt dịch có sẵn")
    parser.add_argument("--dry-run", action="store_true", help="Chỉ lấy transcript, phân vai và dịch rồi in bảng dàn vai; không TTS")
    args = parser.parse_args()

    run_full_podcast(
        url=args.url,
        chapter_spec=args.chapter,
        host_voice=args.host_voice,
        guest_voice=args.guest_voice,
        huberman_voice=args.huberman_voice,
        narrator_voice=args.narrator_voice,
        speaker_voice=args.speaker_voice,
        part_name=args.part_name,
        engine=args.engine,
        speed=args.speed,
        bitrate_kbps=args.bitrate,
        model=args.model,
        add_critique=not args.no_critique,
        send_telegram=not args.no_telegram,
        cached_turns_file=args.cached_turns,
        output_part_only=args.output_part_only,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
