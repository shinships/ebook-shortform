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
from ebook_translator.core.speakers import detect_speakers, SpeakerPlan, Speaker
from ebook_translator.core.article import translate_turns, clean_text_for_tts
from ebook_translator.core.llm import LLMClient
from ebook_translator.core.tts import (
    load_env,
    resolve_voice_code,
    get_reader_name,
    ensure_under_telegram_limit,
    describe_cast,
    estimate_duration_sec,
)
from ebook_translator.core.podcast_rss import embed_cover_to_mp3, update_podcast_feed
from generate_podcast import build_full_podcast_turns, render_full_podcast_episodes
from send_to_telegram import send_document

ENV_PATH = PROJECT_DIR / ".env"
PODCASTS_DIR = PROJECT_DIR / "output" / "podcasts"
PROCESSING_DIR = PROJECT_DIR / "processing"


def run_full_podcast(
    url: str,
    chapter_spec: str,
    host_voice: str = "Minh Quân",
    guest_voice: str = "Ngọc Huyền",
    engine: str = "vieneu",
    speed: float = 1.15,
    bitrate_kbps: int = 192,
    model: str = "gemini-3.7-flash",
    add_critique: bool = True,
    send_telegram: bool = True,
    cached_turns_file: str | None = None,
) -> list[Path]:
    PODCASTS_DIR.mkdir(parents=True, exist_ok=True)
    PROCESSING_DIR.mkdir(parents=True, exist_ok=True)

    env = load_env(ENV_PATH)
    llm = LLMClient(model=model)

    print(f"\n========================================================")
    print(f"🎬 KHỞI ĐỘNG DÂY CHUYỀN PODCAST ĐẦY ĐỦ + PHẢN BIỆN")
    print(f"🔗 Video: {url}")
    print(f"📑 Chapters: {chapter_spec}")
    print(f"🎙️ Engine: {engine} | Tốc độ: {speed}x | Bitrate: {bitrate_kbps}kbps")
    print(f"👤 Host: {host_voice} | 👩 Khách mời: {guest_voice}")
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

    video_info = {
        "title": getattr(article, "video_title", "") or article.title,
        "channel": article.author,
        "description": "",
    }

    # 2. Phân vai người nói
    print(f"\n👥 [2/6] Đang nhận diện các nhân vật và lượt nói...")
    plan = detect_speakers(article.text, video_info, llm=llm)
    print(f"   🗣️ Nguồn nhận diện: {plan.source} | {len(plan.speakers)} người nói | {len(plan.turns)} lượt đối thoại")
    for sp in plan.speakers:
        print(f"      • [{sp.id}] {sp.name} ({sp.gender}, vai trò: {sp.role})")

    # Ánh xạ giọng đọc theo yêu cầu người dùng
    voice_map: dict[str, str] = {}
    for sp in plan.speakers:
        name_lower = sp.name.lower()
        if "huberman" in name_lower or sp.role == "host" or sp.gender == "male":
            voice_map[sp.id] = host_voice
        elif "fei" in name_lower or sp.role == "guest" or sp.gender == "female":
            voice_map[sp.id] = guest_voice
        else:
            voice_map[sp.id] = host_voice

    # Bảo đảm podcast đối thoại có ít nhất một giọng nam và một giọng nữ,
    # kể cả khi metadata phụ đề không xác định được giới tính người dẫn.
    speaker_voices = {voice_map[sp.id] for sp in plan.speakers}
    if len(plan.speakers) >= 2 and len(speaker_voices) == 1:
        female_candidate = next(
            (sp for sp in plan.speakers if sp.gender == "female"),
            plan.speakers[-1],
        )
        voice_map[female_candidate.id] = guest_voice

    voice_map["HOST"] = host_voice
    print(f"   🎭 Dàn giọng đọc: {describe_cast(voice_map, engine)}")

    # 3. Dịch thuật theo lượt (hoặc dùng cache nếu có)
    vi_turns: list[tuple[str, str]] = []
    checkpoint_path = PROCESSING_DIR / f"{article.safe_stem}_{chapter_spec.replace(',', '_')}_turns.json"

    if cached_turns_file and Path(cached_turns_file).exists():
        print(f"\n📝 [3/6] Sử dụng bản dịch lượt thoại có sẵn từ: {cached_turns_file}")
        data = json.loads(Path(cached_turns_file).read_text(encoding="utf-8"))
        vi_turns = [tuple(t) for t in data["turns"]]
        title_vi = data.get("title_vi", "")
    elif checkpoint_path.exists():
        print(f"\n📝 [3/6] Phát hiện bản dịch checkpoint có sẵn: {checkpoint_path}")
        data = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        vi_turns = [tuple(t) for t in data["turns"]]
        title_vi = data.get("title_vi", "")
    else:
        print(f"\n🧠 [3/6] Đang dịch {len(plan.turns)} lượt thoại sang tiếng Việt...")
        vi_turns = translate_turns(
            plan.turns,
            llm=llm,
            title=article.title,
            author=article.author,
        )
        if not vi_turns:
            sys.exit("❌ Bản dịch rỗng.")

        # Dịch tiêu đề
        try:
            title_vi = llm.complete(
                system="Dịch tiêu đề video sau sang tiếng Việt súc tích, tự nhiên, không giải thích:",
                messages=[{"role": "user", "content": article.video_title or article.title}],
                max_tokens=100,
            ).strip().strip('"\'*#')
        except Exception:
            title_vi = article.video_title or article.title

        title_vi = f"{title_vi} (Chương 6-12)"
        checkpoint_path.write_text(
            json.dumps({"title_vi": title_vi, "turns": vi_turns}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"   💾 Đã lưu checkpoint bản dịch tại: {checkpoint_path}")

    total_vi_chars = sum(len(t) for _, t in vi_turns)
    print(f"   ✅ Bản dịch hoàn tất: {len(vi_turns)} lượt nói, {total_vi_chars} ký tự")
    print(f"   🏷️ Tiêu đề tiếng Việt: {title_vi}")

    # Cập nhật lại speaker plan với lượt dịch
    plan.turns = vi_turns

    # Tên định danh chuẩn theo TIÊU ĐỀ VIDEO gốc (không dùng tên chapter làm tên podcast)
    vtitle = article.video_title or article.title
    clean_vtitle = re.sub(r"[^\w\s-]", "", vtitle).strip()
    clean_vtitle = re.sub(r"[-\s]+", "_", clean_vtitle)
    video_stem = re.sub(r"_+", "_", clean_vtitle).strip("_")[:80]

    # 4. Dựng kịch bản tập & Viết chương phản biện
    print(f"\n📚 [4/6] Đang biên soạn kịch bản tập và chương phản biện mở rộng...")
    host_reader_name = get_reader_name(host_voice, engine)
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
    )

    if not episodes:
        sys.exit("❌ Không dựng được kịch bản tập.")

    print(f"   📦 Đã phân chia thành {len(episodes)} tập nghe cân đối.")
    for i, ep in enumerate(episodes, 1):
        suffix = f"_phan_{i:02d}" if len(episodes) > 1 else ""
        script_file = PODCASTS_DIR / f"{video_stem}{suffix}_script.txt"
        script_file.write_text("\n\n".join(f"[{sid}] {text}" for sid, text in ep), encoding="utf-8")

        # Tạo file markdown companion để feed RSS hiển thị trọn vẹn tiêu đề video
        part_label = f"Phần {i}" if len(episodes) > 1 else ""
        md_file = PODCASTS_DIR / f"{video_stem}{suffix}.md"
        md_title = f"{vtitle} ({part_label})" if part_label else vtitle
        md_content = f"# {md_title}\n\n**🎬 Video gốc:** [{vtitle}]({url})\n**👤 Diễn giả:** {article.author}\n**🎧 Định dạng:** Podcast Đầy Đủ Đa Giọng\n"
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
        for i, pth in enumerate(paths, 1):
            part_str = f" — Phần {i}/{len(paths)}" if len(paths) > 1 else ""
            size_mb = pth.stat().st_size / (1024 * 1024)
            caption = "\n".join([
                f"🎧 <b>{title_vi}</b>{part_str}",
                f"🎬 <b>Video gốc:</b> <i>{article.video_title or article.title}</i>",
                f"👤 <b>Diễn giả:</b> {article.author} & Dr. Fei-Fei Li",
                f"🎭 <b>Dàn giọng:</b> {describe_cast(voice_map, engine)}",
                f"🎙️ {engine_label} 48kHz ({speed}x) • {size_mb:.1f} MB",
                f"💡 <i>Toàn văn hội thoại đàm thoại + Chương phản biện mở rộng ở cuối tập.</i>",
                f"#podcast #daydu #phanbien #huberman #feifeili",
            ])
            success = send_document(
                bot_token=bot_token,
                chat_id=chat_id,
                file_path=pth,
                topic_id=topic_id,
                caption=caption,
                title=f"{title_vi}{part_str}",
                performer=f"{article.author} • {host_reader_name}",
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
    parser.add_argument("--url", default="https://www.youtube.com/watch?v=N5AQFYtqx8Q", help="URL YouTube")
    parser.add_argument("--chapter", default="6-8,10-12", help="Dải chapter (mặc định: 6-8,10-12)")
    parser.add_argument("--host-voice", default="Minh Quân", help="Giọng Host & Huberman (Mặc định: Minh Quân)")
    parser.add_argument("--guest-voice", default="Ngọc Huyền", help="Giọng Khách mời Fei-Fei Li (Mặc định: Ngọc Huyền)")
    parser.add_argument("--engine", default="vieneu", choices=["vieneu", "zerotts", "vbee"], help="TTS Engine")
    parser.add_argument("--speed", type=float, default=1.15, help="Tốc độ đọc (Mặc định: 1.15x)")
    parser.add_argument("--bitrate", type=int, default=192, help="Bitrate kbps (Mặc định: 192)")
    parser.add_argument("--model", default="gemini-3.7-flash", help="Model LLM dịch và biên soạn")
    parser.add_argument("--no-critique", action="store_true", help="Không thêm chương phản biện cuối tập")
    parser.add_argument("--no-telegram", action="store_true", help="Không gửi Telegram")
    parser.add_argument("--cached-turns", help="Đường dẫn file JSON lượt dịch có sẵn")
    args = parser.parse_args()

    run_full_podcast(
        url=args.url,
        chapter_spec=args.chapter,
        host_voice=args.host_voice,
        guest_voice=args.guest_voice,
        engine=args.engine,
        speed=args.speed,
        bitrate_kbps=args.bitrate,
        model=args.model,
        add_critique=not args.no_critique,
        send_telegram=not args.no_telegram,
        cached_turns_file=args.cached_turns,
    )


if __name__ == "__main__":
    main()
