#!/usr/bin/env python3
"""generate_podcast.py — Tự động tạo audio tóm tắt sách phong cách Podcast bằng ZeroTTS (mặc định), VieNeu-TTS v3 Turbo hoặc Vbee API.

Quy trình:
1. Nhận file tóm tắt (Markdown / Text / Ebook).
2. Dùng Gemini biên soạn kịch bản Podcast tự nhiên, đàm thoại lôi cuốn.
3. Chuyển đổi thành file âm thanh giọng đọc tiếng Việt chân thực (MP3 48kHz).
   - Mặc định: ZeroTTS (chạy real-time trên CPU, độ trễ cực thấp, WER 1.03%, âm thanh 48kHz).
   - Tùy chọn: VieNeu-TTS v3 Turbo (on-device 48kHz, voice cloning).
   - Tùy chọn: Vbee AIVoice API (Cloud).
4. Lưu trữ vào output/podcasts/.
5. (Tùy chọn) Gửi file Podcast MP3 qua Telegram.

Cách dùng:
  python scripts/generate_podcast.py Remote_Office_Not_Required_short.md
  python scripts/generate_podcast.py Remote_Office_Not_Required_short.md --voice "maichi"
  python scripts/generate_podcast.py Remote_Office_Not_Required_short.md --voice "giahuy" --speed 1.15 --telegram
  python scripts/generate_podcast.py Remote_Office_Not_Required_short.md --engine vieneu --voice "Thái Sơn"
  python scripts/generate_podcast.py Remote_Office_Not_Required_short.md --engine vbee --voice maiphuong
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable


PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR / "src"))

from ebook_translator.core.llm import LLMClient
from ebook_translator.core.tts import (
    DEFAULT_FALLBACK_VOICE_VIENEU,
    DEFAULT_FALLBACK_VOICE_ZEROTTS,
    POPULAR_VOICES,
    VBEE_POPULAR_VOICES,
    VIENEU_POPULAR_VOICES,
    VOICE_ALIASES,
    VOICE_TO_READER_NAME,
    ZEROTTS_POPULAR_VOICES,
    call_tts,
    call_vbee_tts,
    call_vieneu_tts,
    call_zerotts_tts,
    get_default_engine,
    get_reader_name,
    load_env,
    print_available_voices,
    resolve_voice_code,
    pick_voices_for_cast,
    describe_cast,
    render_multivoice,
    split_into_episodes,
    episode_output_paths,
    ensure_under_telegram_limit,
    estimate_duration_sec,
    audio_qa,
    format_audio_qa,
    write_mp3_chapters,
)
from ebook_translator.core.article import clean_text_for_tts
from ebook_translator.core.podcast_rss import write_episode_notes
from ebook_translator.core.speakers import SpeakerPlan, detect_speakers

ENV_PATH = PROJECT_DIR / ".env"
PODCASTS_DIR = PROJECT_DIR / "output" / "podcasts"

DEFAULT_VOICE = resolve_voice_code()
PODCAST_SCRIPT_TEMPERATURE = 0.7  # văn nói cần tự nhiên hơn tóm tắt

# Độ dài mục tiêu (ký tự) và trần nguồn đưa vào prompt cho từng chế độ.
PODCAST_TARGET_CHARS = {"quick": (2500, 3500), "deep": (6500, 8500)}
PODCAST_SOURCE_MAX_CHARS = {"quick": 20_000, "deep": 80_000}
CONDENSE_CHUNK_CHARS = 25_000

# Cụm sáo rỗng lặp lại nhiều nhất trong 56 kịch bản cũ (đếm ngày 2026-09-30).
BANNED_PHRASES = (
    "bẻ khóa", "mổ xẻ", "gai góc", "trần trụi", "khủng khiếp", "thảm hại", "tàn nhẫn",
    "phũ phàng", "kiệt tác", "đắt giá", "cú hích", "thay đổi cuộc chơi", "vũ khí bí mật",
)
# Từ đệm dùng quá tay (~10 lần/kịch bản): chỉ giới hạn, không cấm.
FILLER_WORDS = ("thực sự", "chính là", "sâu sắc", "cốt lõi")
FILLER_MAX_PER_SCRIPT = 3


def spoken_style_rules() -> str:
    banned = ", ".join(f"'{p}'" for p in BANNED_PHRASES)
    fillers = ", ".join(f"'{w}'" for w in FILLER_WORDS)
    return (
        "Phong cách văn nói:\n"
        "- Câu ngắn, mỗi câu một ý, như đang nói chuyện với một người bạn thông minh.\n"
        "- Cụ thể thay vì phóng đại: dùng ví dụ, số liệu, câu chuyện trong tài liệu thay cho tính từ mạnh.\n"
        f"- Không dùng các cụm sáo rỗng: {banned}.\n"
        f"- Tiết chế từ đệm {fillers}: mỗi từ tối đa {FILLER_MAX_PER_SCRIPT} lần cả bài.\n"
        "- Thuật ngữ tiếng Anh: nói bằng tiếng Việt; chỉ giữ tiếng Anh khi không có từ tương đương, "
        "tối đa một lần, không đặt trong ngoặc.\n"
        "- Mỗi tên riêng giữ đúng một cách viết trong cả bài.\n"
        "- Chỉ nói điều có trong tài liệu; khi bình luận, nói rõ đó là góc nhìn của bạn và không bịa số liệu.\n"
    )


def script_style_issues(script: str) -> list[str]:
    """Các vấn đề văn phong đếm được trong kịch bản (rỗng = đạt)."""
    lower = script.lower()
    issues = [f"cụm sáo rỗng '{p}' ({lower.count(p)} lần)" for p in BANNED_PHRASES if p in lower]
    issues += [
        f"từ đệm '{w}' dùng {lower.count(w)} lần (tối đa {FILLER_MAX_PER_SCRIPT})"
        for w in FILLER_WORDS
        if lower.count(w) > FILLER_MAX_PER_SCRIPT
    ]
    return issues


def revise_script_if_needed(
    script: str,
    llm: LLMClient,
    system_prompt: str,
    min_chars: int,
    max_chars: int,
    max_tokens: int,
) -> str:
    """Một lượt sửa nếu kịch bản lệch độ dài (±20%) hoặc dính cụm sáo rỗng."""
    problems = script_style_issues(script)
    n = len(script)
    if n < min_chars * 0.8:
        problems.append(f"quá ngắn ({n:,} ký tự, cần {min_chars:,}-{max_chars:,}): mở rộng bằng ví dụ và giải thích có trong tài liệu")
    elif n > max_chars * 1.2:
        problems.append(f"quá dài ({n:,} ký tự, cần {min_chars:,}-{max_chars:,}): rút gọn, bỏ ý lặp")
    if not problems:
        return script

    print(f"✏️ Sửa kịch bản: {'; '.join(problems)}", file=sys.stderr)
    revised = llm.complete(
        system=system_prompt,
        messages=[{
            "role": "user",
            "content": (
                "Sửa kịch bản dưới đây để khắc phục các vấn đề sau, giữ nguyên nội dung, "
                "giọng Host và cấu trúc mở đầu/kết thúc. Chỉ trả về kịch bản đã sửa.\n- "
                + "\n- ".join(problems)
                + f"\n\nKịch bản:\n{script}"
            ),
        }],
        max_tokens=max_tokens,
        temperature=PODCAST_SCRIPT_TEMPERATURE,
    )
    # Bản sửa hỏng (rỗng / cụt hẳn) thì giữ bản gốc
    return revised if len(revised) >= min(n, min_chars) * 0.7 else script


def _split_paragraph_chunks(text: str, max_chars: int) -> list[str]:
    chunks: list[str] = []
    cur = ""
    for para in re.split(r"\n\s*\n", text):
        if cur and len(cur) + len(para) > max_chars:
            chunks.append(cur)
            cur = ""
        while len(para) > max_chars:  # đoạn quá dài: cắt cứng
            chunks.append(para[:max_chars])
            para = para[max_chars:]
        cur = f"{cur}\n\n{para}" if cur else para
    if cur.strip():
        chunks.append(cur)
    return chunks


def condense_source(text: str, llm: LLMClient, max_chars: int, title: str, max_passes: int = 2) -> str:
    """Cô đọng nguồn dài về dưới max_chars bằng notes theo từng đoạn (map-reduce).

    Giữ đủ các phần của tài liệu thay vì cắt đầu/cuối. Chỉ cắt cứng khi cô đọng
    hai lượt vẫn còn quá dài (có cảnh báo).
    """
    for n_pass in range(1, max_passes + 1):
        if len(text) <= max_chars:
            return text
        chunks = _split_paragraph_chunks(text, CONDENSE_CHUNK_CHARS)
        # Mỗi chunk nhận phần ngân sách tương ứng, để tổng notes vừa max_chars.
        budget = max(1500, int(max_chars * 0.9 / max(1, len(chunks))))
        print(f"📚 Nguồn {len(text):,} ký tự > {max_chars:,}: cô đọng lượt {n_pass} ({len(chunks)} phần, ~{budget:,} ký tự/phần)...")
        notes = []
        for i, chunk in enumerate(chunks, 1):
            notes.append(llm.complete(
                system="Bạn trích ghi chú trung thực, chi tiết từ tài liệu để người khác viết kịch bản podcast.",
                messages=[{
                    "role": "user",
                    "content": (
                        f"Phần {i}/{len(chunks)} của '{title}'. Viết ghi chú tiếng Việt dạng gạch đầu dòng, "
                        f"tối đa khoảng {budget:,} ký tự: luận điểm và lý lẽ, ví dụ, câu chuyện, số liệu. "
                        f"Giữ nguyên số liệu, tên riêng. Không bình luận thêm.\n\n{chunk}"
                    ),
                }],
                max_tokens=max(1000, budget // 2),
                temperature=0.3,
            ).strip())
        text = "\n\n".join(notes)
    if len(text) > max_chars:
        print(f"⚠️ Sau {max_passes} lượt cô đọng vẫn còn {len(text):,} ký tự, cắt còn {max_chars:,}.", file=sys.stderr)
        text = text[:max_chars]
    return text


# ── Dọn dẹp chỉ dẫn sân khấu ──

# Chỉ xoá đúng các chỉ dẫn sân khấu, KHÔNG xoá mọi cụm trong ngoặc. Bản cũ dùng
# re.sub(r"\(.*?\)", "", script) nên nuốt luôn các chú giải thuật ngữ tiếng Anh
# mà ARTICLE_TRANSLATE_SYSTEM_PROMPT cố ý yêu cầu chèn vào, ví dụ
# "Chế độ Nhà sáng lập (Founder Mode)" -> "Chế độ Nhà sáng lập".
_STAGE_CUE_WORDS = (
    r"nhạc\s*nền|nhạc\s*hiệu|intro|outro|sfx|sound|bgm|music|"
    r"host|mc|người\s*dẫn|dẫn\s*chuyện|narrator|"
    r"ngưng|ngừng|ngắt\s*nghỉ|pause|beat|cười|laugh|thở|"
    r"chuyển\s*cảnh|fade|transition|hiệu\s*ứng"
)

_STAGE_PATTERNS = [
    # [bất kỳ thứ gì trong ngoặc vuông] — luôn là chỉ dẫn sân khấu
    re.compile(r"\[[^\]\n]{0,120}\]"),
    # (Host:) (MC nói:) (Nhạc nền lên) ...
    re.compile(rf"\(\s*(?:{_STAGE_CUE_WORDS})\b[^)\n]{{0,80}}\)", re.IGNORECASE),
    # (...: nội dung) — dấu hai chấm trong ngoặc gần như luôn là chỉ dẫn
    re.compile(r"\(\s*[^)\n]{0,30}:\s*[^)\n]{0,80}\)"),
]


def strip_stage_directions(text: str) -> str:
    """Xoá chỉ dẫn sân khấu nhưng GIỮ chú giải thuật ngữ trong ngoặc đơn."""
    if not text:
        return ""
    for pattern in _STAGE_PATTERNS:
        text = pattern.sub("", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r" +([,.!?;:])", r"\1", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# ── Chương phản biện & mở rộng ──

_CRITIQUE_SYSTEM = (
    "Bạn là một nhà phân tích phản biện sắc sảo và là Host podcast chuyên về kinh doanh, "
    "tư duy hệ thống và công nghệ.\n"
    "Tên của bạn (Host) là: {reader_name}.\n"
    "Người nghe VỪA NGHE XONG toàn văn nội dung gốc. Nhiệm vụ của bạn KHÔNG phải tóm tắt lại, "
    "mà là bổ sung một CHƯƠNG BÌNH LUẬN PHẢN BIỆN & MỞ RỘNG (~{target_chars} ký tự tiếng Việt).\n\n"
    "Nguyên tắc biên kịch:\n"
    "1. KHÔNG TÓM TẮT LẠI: Tuyệt đối không kể lại nội dung người nghe vừa nghe. Chỉ nhắc lại một "
    "luận điểm ở mức đủ để người nghe định vị, rồi đi thẳng vào phần bình luận.\n"
    "2. PHẢN BIỆN & ĐỐI CHIẾU ĐA CHIỀU: Chỉ ra các điểm mù và giới hạn của tác giả/diễn giả — "
    "khi nào lời khuyên này phản tác dụng? Nó ngầm giả định điều gì về bối cảnh, nguồn lực, "
    "quy mô? Đối chiếu với các trường phái tư duy khác; chỉ liên hệ bối cảnh hiện nay "
    "khi thật sự liên quan.\n"
    "3. KHUNG THỰC THI & HEURISTICS (DO & DON'T): Phân tích cụ thể 'Việc CẦN LÀM' vs "
    "'Bẫy CẦN TRÁNH', kèm câu hỏi tự kiểm toán (Self-Audit) để người nghe soi chiếu vào "
    "công việc và đời sống của chính mình.\n"
    "4. TRUNG THỰC TRÍ TUỆ: Nêu cả chỗ bạn thấy lập luận gốc thực sự vững, không phản biện "
    "lấy được. Nếu một luận điểm đúng, hãy nói rõ vì sao nó đúng.\n"
    "5. VĂN NÓI LIỀN MẠCH: Xưng 'tôi là {reader_name}' và 'các bạn'. Tuyệt đối KHÔNG đọc gạch "
    "đầu dòng hay số thứ tự máy móc; dùng câu chuyển tiếp mềm mại.\n"
    "6. LOẠI BỎ QUẢNG CÁO & KÊU GỌI: Bỏ hoàn toàn mọi đoạn quảng cáo nhà tài trợ, mã giảm giá, lời mời dùng thử sản phẩm, kêu gọi like/subscribe/bấm chuông, quảng bá khóa học hay newsletter của diễn giả, và lời nhắc link trong phần mô tả. Không nhắc lại tên nhà tài trợ. Nếu một đoạn chỉ là quảng cáo, bỏ hẳn và nối mạch nội dung liền trước và sau cho tự nhiên.\n"
    "7. ĐỊNH DẠNG: CHỈ xuất văn bản thuần để máy đọc. Không markdown, không [Nhạc nền], "
    "không (Host:)."
)


def generate_critique_section(
    content_vi: str,
    book_title: str,
    reader_name: str,
    video_info: dict | None = None,
    part_label: str | None = None,
    is_final: bool = True,
    llm: LLMClient | None = None,
    target_chars: int = 3500,
) -> str:
    """Sinh chương 'Góc nhìn phản biện & mở rộng' nối vào cuối một tập.

    Chạy theo TỪNG TẬP với nội dung của chính tập đó, nên mỗi tập tự đứng được.
    Tập cuối bổ sung thêm phần tổng kết toàn bộ nội dung.
    """
    llm = llm or LLMClient()
    video_info = video_info or {}

    scope = f" (phần {part_label})" if part_label else ""
    if not is_final:
        closing = (
            "Đây CHƯA phải phần cuối; hãy kết thúc bằng một câu dẫn dắt sang phần tiếp theo, "
            "không chào tạm biệt.\n"
        )
    elif part_label:
        closing = (
            "Đây là phần CUỐI CÙNG của loạt tập này, nên hãy khép lại bằng một đúc kết xuyên suốt "
            "toàn bộ nội dung và một lời chào ấm áp.\n"
        )
    else:
        # Tập đơn lẻ: không nhắc "loạt tập" (model sẽ bịa ra một chuỗi nội dung không có thật).
        closing = "Hãy khép lại bằng một câu đúc kết ngắn và lời chào tạm biệt.\n"

    source_line = ""
    if video_info.get("channel"):
        source_line = f"Nguồn: kênh {video_info['channel']}\n"

    # Nội dung dài thì lấy mẫu đầu + cuối, NHƯNG có cảnh báo rõ ràng (khác hẳn
    # bản deep cũ vốn cắt âm thầm ở generate_podcast.py:98).
    max_input = 60000
    if len(content_vi) > max_input:
        head, tail = int(max_input * 0.6), int(max_input * 0.4)
        print(
            f"ℹ️ [phản biện] Nội dung tập dài {len(content_vi)} ký tự, lấy mẫu "
            f"{head} đầu + {tail} cuối để viết bình luận (phần thân podcast vẫn ĐẦY ĐỦ).",
            file=sys.stderr,
        )
        sample = content_vi[:head] + "\n\n[... phần giữa ...]\n\n" + content_vi[-tail:]
    else:
        sample = content_vi

    system_prompt = (
        _CRITIQUE_SYSTEM.format(reader_name=reader_name, target_chars=target_chars)
        + "\n\n" + spoken_style_rules()
    )
    if target_chars < 1500:
        system_prompt += (
            "\n\nNội dung gốc ngắn nên phần bình luận cũng phải NGẮN (~{n} ký tự): chỉ chọn 1-2 điểm "
            "đáng bàn nhất, bỏ khung Do/Don't và câu hỏi tự kiểm toán nếu không đủ chỗ.".format(n=target_chars)
        )
    prompt = (
        f"Nội dung gốc mà người nghe vừa nghe xong{scope}: '{book_title}'\n"
        f"{source_line}{closing}\n"
        f"Hãy viết chương bình luận phản biện & mở rộng (~{target_chars} ký tự) để máy đọc "
        f"bằng giọng Host {reader_name}:\n\n{sample}"
    )

    print(f"🧠 Đang dùng AI ({llm.model}) viết chương Phản Biện & Mở Rộng{scope} với Host [{reader_name}]...")
    raw = llm.complete(
        system=system_prompt,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=6000,
        temperature=PODCAST_SCRIPT_TEMPERATURE,
    )

    script = strip_stage_directions(raw)
    script = script.replace("**", "").replace("##", "").replace("#", "").strip()
    from ebook_translator.core.tts import sanitize_repetitions

    clean = sanitize_repetitions(script)
    if len(script) - len(clean) > 50:
        print(
            f"⚠️ Đã khử {len(script) - len(clean)} ký tự lặp trong chương phản biện.",
            file=sys.stderr,
        )
    return clean


# ── Dựng kịch bản Podcast Đầy Đủ (toàn văn + phản biện) ──

HOST_SPEAKER_ID = "HOST"


def _pick(seed: str, options: tuple[str, ...]) -> str:
    """Chọn một mẫu câu cố định theo seed: đổi giữa các tập, ổn định khi render lại."""
    digest = hashlib.sha1(seed.encode("utf-8")).digest()
    return options[digest[0] % len(options)]


CRITIQUE_SHARE = 0.25
CRITIQUE_MIN_CHARS = 800
CRITIQUE_MAX_CHARS = 3500
_GENERIC_NAMES = ("khách mời", "người dẫn", "người nói", "diễn giả", "host", "guest", "speaker")


def critique_target_chars(body_chars: int) -> int:
    """Phần phản biện tỉ lệ với nội dung: clip 2 phút không cần 5 phút bình luận."""
    return int(max(CRITIQUE_MIN_CHARS, min(CRITIQUE_MAX_CHARS, CRITIQUE_SHARE * body_chars)))


def cast_intro_line(speaker_plan: SpeakerPlan | None, max_names: int = 3) -> str:
    """Câu giới thiệu dàn người nói: bỏ tên trùng và nhãn chung chung, tối đa 3 tên."""
    if not speaker_plan or not speaker_plan.is_multi:
        return ""
    share = speaker_plan.talk_share
    ordered = sorted(speaker_plan.speakers, key=lambda sp: -share.get(sp.id, 0.0))
    names: list[str] = []
    for sp in ordered:
        name = (sp.name or "").strip()
        low = name.lower()
        if (
            not name or re.fullmatch(r"S\d+", name)
            or any(low.startswith(g) for g in _GENERIC_NAMES)
            or low in (n.lower() for n in names)
        ):
            continue
        names.append(name)
    others = len(speaker_plan.speakers) - min(len(names), max_names)
    shown = names[:max_names]
    if not shown:
        return f" Nội dung có {len(speaker_plan.speakers)} người nói."
    if len(speaker_plan.speakers) == 2 and len(shown) == 2:
        return f" Nội dung là cuộc trò chuyện giữa {shown[0]} và {shown[1]}."
    listed = ", ".join(shown[:-1]) + f" và {shown[-1]}" if len(shown) > 1 else shown[0]
    if others > 0:
        listed = ", ".join(shown) + f" cùng {others} người khác"
    return f" Nội dung có sự tham gia của {listed}."


def cast_notes_lines(speaker_plan: SpeakerPlan | None, voice_map: dict[str, str], engine: str | None) -> list[str]:
    """Dòng show notes cho dàn vai: 'Tên → giọng Đọc · 45%'."""
    if not speaker_plan or not speaker_plan.is_multi:
        return []
    share = speaker_plan.talk_share
    lines = []
    for sp in sorted(speaker_plan.speakers, key=lambda x: -share.get(x.id, 0.0)):
        voice = voice_map.get(sp.id)
        reader = get_reader_name(voice, engine=engine) if voice else "?"
        pct = f" · {share[sp.id]:.0%}" if sp.id in share else ""
        lines.append(f"{sp.name or sp.id} → giọng {reader}{pct}")
    host = voice_map.get(HOST_SPEAKER_ID)
    if host:
        lines.append(f"Lời dẫn & phản biện → giọng {get_reader_name(host, engine=engine)}")
    return lines


def natural_turn_gap(prev_turn: tuple[str, str], turn: tuple[str, str]) -> float:
    """Khoảng lặng khi đổi người nói, theo nhịp hội thoại thật.

    Đối đáp nhanh (hai lượt ngắn) nghỉ ngắn; chuyển giữa lời dẫn của Host và
    nội dung gốc nghỉ dài hơn để người nghe nhận ra đã sang phần khác.
    """
    (prev_sid, prev_text), (sid, text) = prev_turn, turn
    if (prev_sid == HOST_SPEAKER_ID) != (sid == HOST_SPEAKER_ID):
        return 1.0
    if len(prev_text) < 150 and len(text) < 150:
        return 0.35
    return 0.6


def _translate_chapter_titles(titles: list[str], llm: LLMClient | None) -> list[str]:
    """Dịch tên chương YouTube bằng một lệnh gọi; lỗi thì giữ nguyên."""
    if not titles or llm is None:
        return titles
    try:
        raw = llm.complete(
            system="Dịch tên các chương video sang tiếng Việt ngắn gọn, giữ tên riêng. CHỈ trả về JSON.",
            messages=[{"role": "user", "content": (
                'Trả về {"titles": [...]} đúng ' + str(len(titles)) + " phần tử, cùng thứ tự:\n"
                + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(titles))
            )}],
            max_tokens=800,
            json_mode=True,
        )
        from ebook_translator.core.glossary import _parse_json

        out = (_parse_json(raw) or {}).get("titles") or []
        if len(out) == len(titles) and all(isinstance(t, str) and t.strip() for t in out):
            return [t.strip() for t in out]
    except Exception as e:
        print(f"⚠️ Không dịch được tên chương: {e}", file=sys.stderr)
    return titles


def _body_chapter_marks(
    body: list[tuple[str, str]],
    turn_times: list[float],
    video_chapters: list[dict],
    llm: LLMClient | None,
) -> dict[int, str]:
    """{chỉ số lượt trong body: tên chương} cho các chương YouTube nằm trong đoạn đã chọn."""
    if not video_chapters or len(turn_times) != len(body) or not body:
        return {}
    lo, hi = turn_times[0] - 1.0, turn_times[-1]
    picked = [c for c in video_chapters if lo <= float(c.get("start_time") or 0) <= hi]
    if len(picked) < 2:
        return {}
    titles = _translate_chapter_titles([str(c.get("title") or "").strip() for c in picked], llm)
    marks: dict[int, str] = {}
    for chap, title in zip(picked, titles):
        start = float(chap.get("start_time") or 0)
        idx = next((i for i, t in enumerate(turn_times) if t >= start - 1.0), None)
        if idx is not None and idx not in marks and title:
            marks[idx] = title
    return marks


def _locate_body_turns(
    body: list[tuple[str, str]],
    episode_bodies: list[list[tuple[str, str]]],
) -> list[tuple[int, int] | None]:
    """Vị trí (tập, chỉ số lượt) của từng lượt body sau khi split_into_episodes có thể cắt lượt dài."""
    pieces = [(e, j, re.sub(r"\s+", "", t)) for e, ep in enumerate(episode_bodies) for j, (_, t) in enumerate(ep)]
    out: list[tuple[int, int] | None] = []
    p = 0
    for _, text in body:
        if p >= len(pieces):
            out.append(None)
            continue
        out.append((pieces[p][0], pieces[p][1]))
        target = len(re.sub(r"\s+", "", text))
        consumed = 0
        while p < len(pieces) and consumed < target:
            consumed += len(pieces[p][2])
            p += 1
    return out


def build_full_podcast_turns(
    vi_turns: list[tuple[str, str]],
    title_vi: str,
    reader_name: str,
    speaker_plan: SpeakerPlan | None = None,
    video_info: dict | None = None,
    engine: str | None = None,
    speed: float = 1.15,
    target_minutes: float = 40.0,
    max_mb: float = 45.0,
    bitrate_kbps: int | None = None,
    llm: LLMClient | None = None,
    add_critique: bool = True,
    turn_times: list[float] | None = None,
    video_chapters: list[dict] | None = None,
    chapter_marks: list[dict[int, str]] | None = None,
) -> list[list[tuple[str, str]]]:
    """Dựng danh sách tập, mỗi tập là [(speaker_id, text)] sẵn sàng render.

    Cấu trúc mỗi tập: lời dẫn của Host → TOÀN VĂN nội dung gốc (không cắt xén,
    đúng giọng từng người nói) → chương 'Góc nhìn phản biện & mở rộng' đọc bằng
    giọng Host.

    Chương phản biện được đặt ở CUỐI mỗi tập với nội dung của chính tập đó, để
    mỗi tập tự đứng được; tập cuối bổ sung phần tổng kết toàn bộ.

    turn_times (mốc gốc của từng lượt, khớp 1-1 với vi_turns) + video_chapters
    cho phép đặt chapter theo chương YouTube: nếu truyền list `chapter_marks`,
    nó được điền {chỉ số lượt trong tập: tên chương} cho từng tập.
    """
    video_info = video_info or {}

    pairs = [
        (sid, clean_text_for_tts(text).strip(), (turn_times[i] if turn_times and len(turn_times) == len(vi_turns) else None))
        for i, (sid, text) in enumerate(vi_turns)
        if text and text.strip()
    ]
    pairs = [(sid, text, t) for sid, text, t in pairs if text]
    body = [(sid, text) for sid, text, _ in pairs]
    body_times = [t for _, _, t in pairs] if all(t is not None for _, _, t in pairs) else []
    if not body:
        return []

    # Cắt tập dựa trên phần THÂN; chương phản biện cộng thêm sau nên trừ hao
    # khoảng 15% trần để tập cuối cùng không vượt hạn mức Telegram.
    body_target = target_minutes * 0.85 if add_critique else target_minutes
    body_max_mb = max_mb * 0.85 if add_critique else max_mb

    episodes = split_into_episodes(
        body,
        target_minutes=body_target,
        max_mb=body_max_mb,
        engine=engine,
        speed=speed,
        bitrate_kbps=bitrate_kbps,
    )
    if not episodes:
        return []

    # Chương YouTube → chỉ số lượt trong từng tập (lời dẫn Host chiếm lượt 0).
    per_episode_marks: list[dict[int, str]] = [{} for _ in episodes]
    marks = _body_chapter_marks(body, body_times, video_chapters or [], llm) if body_times else {}
    if marks:
        where = _locate_body_turns(body, episodes)
        for body_idx, title in marks.items():
            loc = where[body_idx] if body_idx < len(where) else None
            if loc is not None:
                per_episode_marks[loc[0]][loc[1] + 1] = title
    if chapter_marks is not None:
        chapter_marks.clear()
        chapter_marks.extend(per_episode_marks)

    n = len(episodes)
    channel = video_info.get("channel") or ""
    cast_line = cast_intro_line(speaker_plan)
    out: list[list[tuple[str, str]]] = []

    for i, ep_body in enumerate(episodes, 1):
        part_label = f"{i}/{n}" if n > 1 else None
        turns: list[tuple[str, str]] = []

        # 1. Lời dẫn mở đầu (giọng Host)
        part_phrase = f", phần {i} trên {n}" if n > 1 else ""
        source_line = f" từ kênh {channel}" if channel else ""
        seed = f"{title_vi}|{i}"
        greeting = _pick(seed, (
            f"Xin chào các bạn, tôi là {reader_name}.",
            f"Chào bạn, {reader_name} đây.",
            f"Rất vui được gặp lại các bạn, tôi là {reader_name}.",
        ))
        plan_line = (
            _pick(seed, (
                "Phần đầu là toàn văn nội dung gốc; cuối tập tôi sẽ chia sẻ vài góc nhìn phản biện và mở rộng.",
                "Chúng ta nghe trọn nội dung gốc trước, rồi cuối tập tôi sẽ bình luận vài điểm đáng bàn.",
                "Tập này giữ nguyên nội dung gốc; phần cuối là vài suy nghĩ phản biện của tôi.",
            ))
            if add_critique else "Chúng ta cùng nghe trọn vẹn nội dung gốc."
        )
        intro = (
            f"{greeting} Hôm nay là {title_vi}{part_phrase}{source_line}.{cast_line} "
            f"{plan_line} Chúng ta bắt đầu."
        )
        turns.append((HOST_SPEAKER_ID, intro))

        # 2. Toàn văn nội dung gốc, giữ đúng giọng từng người nói
        turns.extend(ep_body)

        # 3. Chương phản biện & mở rộng (giọng Host)
        if add_critique:
            ep_text = "\n\n".join(t for _, t in ep_body)
            part_suffix = f" của phần {i}" if n > 1 else ""
            transition = _pick(seed, (
                f"Vâng, đó là toàn bộ nội dung gốc{part_suffix}. Bây giờ tôi xin chia sẻ vài góc nhìn phản biện và mở rộng.",
                f"Nội dung gốc{part_suffix} đến đây là hết. Giờ là phần bình luận của tôi.",
                f"Chúng ta vừa nghe xong nội dung gốc{part_suffix}. Tôi muốn dành vài phút để bàn thêm về nó.",
            ))
            turns.append((HOST_SPEAKER_ID, transition))
            try:
                critique = generate_critique_section(
                    content_vi=ep_text,
                    book_title=title_vi,
                    reader_name=reader_name,
                    video_info=video_info,
                    part_label=part_label,
                    is_final=(i == n),
                    llm=llm,
                    target_chars=critique_target_chars(len(ep_text)),
                )
                if critique:
                    turns.append((HOST_SPEAKER_ID, critique))
            except Exception as e:
                print(
                    f"⚠️ Không viết được chương phản biện cho tập {i}/{n}: {e}. "
                    f"Tập vẫn được xuất với đầy đủ nội dung gốc.",
                    file=sys.stderr,
                )

        out.append(turns)

    return out


def full_podcast_chapters(
    turn_starts: list[tuple[str, float]],
    marks: dict[int, str] | None = None,
) -> list[tuple[float, str]]:
    """Chapter cho một tập Podcast Đầy Đủ: lời dẫn → nội dung gốc → phản biện.

    Nội dung gốc do các giọng S1/S2... đọc, còn lời dẫn và phản biện do HOST
    đọc, nên ranh giới chương chính là chỗ đổi giữa HOST và người nói gốc.
    `marks` ({chỉ số lượt: tên chương YouTube}) chia nhỏ phần nội dung gốc.
    """
    chapters: list[tuple[float, str]] = []
    seen_body = False
    for i, (sid, start) in enumerate(turn_starts):
        if i == 0 and sid == HOST_SPEAKER_ID:
            chapters.append((0.0, "Giới thiệu"))
        elif sid != HOST_SPEAKER_ID and not seen_body:
            chapters.append((start, (marks or {}).get(i, "Nội dung gốc")))
            seen_body = True
        elif sid != HOST_SPEAKER_ID and marks and i in marks:
            chapters.append((start, marks[i]))
        elif sid == HOST_SPEAKER_ID and seen_body:
            chapters.append((start, "Góc nhìn phản biện & mở rộng"))
            break
    return chapters


def render_full_podcast_episodes(
    episodes: list[list[tuple[str, str]]],
    base_output: Path,
    voice_map: dict[str, str],
    engine: str | None = None,
    speed: float = 1.15,
    bitrate: str | None = None,
    progress: Callable[[int, int, int, int], None] | None = None,
    chapter_marks: list[dict[int, str]] | None = None,
    cast_notes: list[str] | None = None,
) -> list[Path]:
    """Render từng tập ra MP3, trả về danh sách file đã tạo thành công.

    chapter_marks: kết quả `build_full_podcast_turns(chapter_marks=...)` để đặt
    chapter theo chương YouTube. cast_notes: dòng dàn vai ghi vào show notes.
    """
    paths = episode_output_paths(Path(base_output), len(episodes))
    done: list[Path] = []

    for i, (turns, out_path) in enumerate(zip(episodes, paths), 1):
        chars = sum(len(t) for _, t in turns)
        est = estimate_duration_sec("x" * chars, engine, speed) / 60
        print(f"\n🎬 [{i}/{len(episodes)}] Đang render '{out_path.name}' — {len(turns)} lượt, ~{est:.1f} phút...")

        def _prog(cur: int, total: int, sid: str, _i=i) -> None:
            if progress:
                progress(_i, len(episodes), cur, total)

        turn_starts: list[tuple[str, float]] = []
        ok = render_multivoice(
            turns=turns,
            output_path=out_path,
            voice_map=voice_map,
            engine=engine,
            speed=speed,
            bitrate=bitrate,
            fallback=True,
            progress=_prog if progress else None,
            turn_starts=turn_starts,
            silence_turn=natural_turn_gap,
        )
        if ok and out_path.exists():
            marks = chapter_marks[i - 1] if chapter_marks and len(chapter_marks) >= i else None
            chapters = full_podcast_chapters(turn_starts, marks)
            if chapters and write_mp3_chapters(out_path, chapters):
                print(f"📑 Đã ghi {len(chapters)} chapter vào {out_path.name}")
            else:
                chapters = []
            if chapters or cast_notes:
                write_episode_notes(out_path, chapters=chapters or None, cast=cast_notes)
            qa = audio_qa(out_path, script_text=" ".join(t for _, t in turns), engine=engine, speed=speed)
            print(f"🔎 [QA] {out_path.name}: {format_audio_qa(qa)}")
            if not qa["ok"]:
                print(f"⚠️ [QA] Tập {i} có dấu hiệu mất/lặp nội dung — nên nghe kiểm tra.", file=sys.stderr)
            ensure_under_telegram_limit(out_path)
            done.append(out_path)
        else:
            print(f"❌ Không render được tập {i}/{len(episodes)}: {out_path.name}", file=sys.stderr)

    return done


def generate_podcast_script(
    text: str,
    book_title: str,
    voice_code: str | None = None,
    mode: str = "quick",
    engine: str | None = None,
) -> str:
    """Sử dụng mô hình AI để chuyển nội dung tóm tắt thành kịch bản Podcast đàm thoại hấp dẫn.
    
    Hỗ trợ 2 chế độ:
    - quick: Podcast Tinh Gọn (8–12 phút, ~2.500 – 3.500 ký tự)
    - deep:  Podcast Chuyên Sâu (20–30 phút, ~6.500 – 8.500 ký tự)
    """
    reader_name = get_reader_name(voice_code, engine=engine)
    llm = LLMClient()
    topic_term = "phân đoạn / chủ đề" if any(k in book_title.lower() for k in ["chương", "chapter", "đoạn", "bài viết"]) else "cuốn sách"
    mode = "deep" if mode == "deep" else "quick"
    min_chars, max_chars = PODCAST_TARGET_CHARS[mode]

    # Nguồn dài: cô đọng bằng map-reduce thay vì cắt đầu/cuối. Bản cũ lấy 45k ký
    # tự đầu + 35k cuối (deep) hoặc 15k đầu (quick), nên phần giữa sách bị bỏ.
    source = condense_source(text, llm, PODCAST_SOURCE_MAX_CHARS[mode], book_title)

    common_rules = (
        f"- Xưng 'tôi là {reader_name}', gọi người nghe là 'các bạn' hoặc 'bạn'. Mở đầu chào và giới thiệu tên; "
        f"kết thúc nhắc lại tên và chào tạm biệt.\n"
        f"- Không đọc gạch đầu dòng hay số thứ tự; dùng câu chuyển tiếp để nối các ý thành một mạch.\n"
        f"- Bỏ hoàn toàn quảng cáo nhà tài trợ, mã giảm giá, lời kêu gọi like/subscribe, quảng bá khóa học "
        f"hay newsletter, lời nhắc link mô tả. Không nhắc tên nhà tài trợ.\n"
        f"- Chỉ xuất văn bản thuần để máy đọc: không [Nhạc nền], không (Host:), không ** hay #.\n\n"
        f"{spoken_style_rules()}"
    )
    if mode == "deep":
        print(f"🧠 Đang dùng AI ({llm.model}) biên soạn Kịch bản Podcast Chuyên Sâu (~25p) với Host [{reader_name}]...")
        system_prompt = (
            f"Bạn là host podcast tiếng Việt về sách và ý tưởng, tên {reader_name}. Viết KỊCH BẢN ĐỘC THOẠI CHUYÊN SÂU "
            f"khoảng 20-30 phút nghe ({min_chars:,} - {max_chars:,} ký tự).\n\n"
            f"Nội dung:\n"
            f"- Đi lần lượt qua các luận điểm lớn của {topic_term} '{book_title}'. Với mỗi luận điểm: nó nói gì, "
            f"vì sao tác giả cho là đúng (cơ chế), và ví dụ / số liệu / câu chuyện cụ thể trong tài liệu.\n"
            f"- Có một phần phản biện: khi nào lời khuyên không áp dụng được hoặc phản tác dụng, và giả định ngầm "
            f"của tác giả. Nói rõ đây là góc nhìn của bạn.\n"
            f"- Kết bằng vài việc nên làm / nên tránh và 2-3 câu hỏi để người nghe tự soi vào công việc, đời sống.\n\n"
            f"Quy tắc chung:\n{common_rules}"
        )
        prompt = (
            f"Tài liệu của {topic_term} '{book_title}'. Viết kịch bản podcast chuyên sâu "
            f"({min_chars:,} - {max_chars:,} ký tự) cho Host {reader_name}:\n\n{source}"
        )
        max_tokens = 8192
    else:
        print(f"🧠 Đang dùng AI ({llm.model}) biên soạn Kịch bản Podcast Nhanh (~10p) với Host [{reader_name}]...")
        system_prompt = (
            f"Bạn là host podcast tiếng Việt về sách và ý tưởng, tên {reader_name}. Viết KỊCH BẢN ĐỘC THOẠI NGẮN "
            f"khoảng 8-12 phút nghe ({min_chars:,} - {max_chars:,} ký tự).\n\n"
            f"Nội dung:\n"
            f"- Mở bằng một câu hỏi, nghịch lý hoặc câu chuyện có trong tài liệu, không đọc tiêu đề khô khan.\n"
            f"- Chọn 2-3 ý quan trọng nhất của {topic_term} '{book_title}'; mỗi ý có một ví dụ cụ thể từ tài liệu. "
            f"Không đưa ví dụ ngoài tài liệu.\n"
            f"- Kết bằng MỘT việc cụ thể người nghe có thể làm ngay hôm nay.\n\n"
            f"Quy tắc chung:\n{common_rules}"
        )
        prompt = (
            f"Tài liệu của {topic_term} '{book_title}'. Viết kịch bản podcast ngắn "
            f"({min_chars:,} - {max_chars:,} ký tự) cho Host {reader_name}:\n\n{source}"
        )
        max_tokens = 4500

    script = llm.complete(
        system=system_prompt,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=max_tokens,
        temperature=PODCAST_SCRIPT_TEMPERATURE,
    )
    script = revise_script_if_needed(script, llm, system_prompt, min_chars, max_chars, max_tokens)

    # Dọn dẹp các ký tự định dạng markdown thừa nếu có
    script = strip_stage_directions(script)
    script = script.replace("**", "").replace("##", "").replace("#", "").strip()

    # Khử hiện tượng lặp từ / lặp câu (hallucination loop) do LLM sinh ra
    from ebook_translator.core.tts import sanitize_repetitions
    clean_script = sanitize_repetitions(script)
    if len(script) - len(clean_script) > 50:
        print(f"⚠️ Phát hiện vòng lặp suy thoái (repetition loop) trong kịch bản do LLM sinh ra! Đã khử {len(script) - len(clean_script)} ký tự lặp.", file=sys.stderr)
    return clean_script



def extract_text_from_file(path: Path) -> str:
    """Trích xuất nội dung văn bản từ file .epub, .md hoặc .txt."""
    ext = path.suffix.lower()
    if ext == ".epub":
        try:
            from ebook_translator.readers.epub_reader import read_epub
            book = read_epub(path)
            parts = []
            for ch in book.chapters:
                clean_txt = re.sub(r"<[^>]+>", " ", ch.html)
                clean_txt = " ".join(clean_txt.split())
                if clean_txt:
                    parts.append(clean_txt)
            return "\n\n".join(parts)
        except Exception as e:
            print(f"Lỗi đọc EPUB: {e}, thử đọc dạng text...", file=sys.stderr)
    return path.read_text(encoding="utf-8", errors="ignore")



def create_podcast_for_book(
    input_file: Path | str,
    voice: str | None = None,
    engine: str | None = None,
    speed: float = 1.15,
    ref_audio: str | Path | None = None,
    send_telegram: bool = False,
    mode: str = "quick",
    use_existing_script: Path | str | None = None,
    script_only: bool = False,
) -> Path | None:
    """Tạo tập podcast hoặc audio đọc toàn văn từ file tóm tắt / markdown và trả về đường dẫn file MP3 hoàn thành.
    
    mode:
    - 'direct': Đọc Toàn Văn (Toàn bộ nội dung file) -> <stem>_audio.mp3
    - 'quick':  Podcast Tinh Gọn (8–12 phút) -> <stem>_podcast_tinh_gon.mp3
    - 'deep':   Podcast Chuyên Sâu (20–30 phút) -> <stem>_podcast_chuyen_sau.mp3
    """
    input_path = Path(input_file)
    if not input_path.exists():
        print(f"❌ Không tìm thấy file: {input_path}", file=sys.stderr)
        return None

    env = load_env(ENV_PATH)
    active_engine = (engine or os.environ.get("TTS_ENGINE") or env.get("TTS_ENGINE") or "zerotts").lower().strip()
    target_voice = resolve_voice_code(voice, engine=active_engine)
    voice_desc = POPULAR_VOICES.get(target_voice, target_voice)
    reader_name = get_reader_name(target_voice, engine=active_engine)

    is_direct = (mode == "direct")
    is_deep = (mode == "deep")

    if is_direct:
        title_type = "Bản Đọc Toàn Văn"
        desc_type = "Bản đọc âm thanh trọn vẹn toàn bộ nội dung bài viết"
    elif is_deep:
        title_type = "Podcast Chuyên Sâu"
        desc_type = (
            "Bản Nghe Masterclass (20–30 phút) — Phân tích chi tiết cơ chế, phản biện đa chiều và ma trận hành động"
        )
    else:
        title_type = "Podcast Tinh Gọn"
        desc_type = "Bản Nghe Tinh Cất (8–12 phút) — Nắm bắt nhanh luận đề và bài học cốt lõi"

    if active_engine == "zerotts":
        engine_label = "ZeroTTS (CPU Real-Time 48kHz)"
    elif active_engine == "vieneu":
        engine_label = "VieNeu-TTS v3 Turbo (On-device 48kHz)"
    else:
        engine_label = "Vbee AIVoice (Cloud)"

    print(f"🎙️ Định dạng: {title_type} ({'Direct Narration' if is_direct else ('Deep Dive' if is_deep else 'Express')})")
    print(f"🎙️ Engine TTS: {engine_label}")
    print(f"🗣️ Giọng đọc: {voice_desc} (Mã: {target_voice}, Người đọc: {reader_name})")

    stem = input_path.stem
    clean_stem = (
        stem.replace("_shortform", "")
        .replace("_short", "")
        .replace("_vn", "")
        .replace("_VN", "")
        .replace(".vi", "")
        .replace("_vi", "")
    )
    PODCASTS_DIR.mkdir(parents=True, exist_ok=True)

    content = extract_text_from_file(input_path)
    clean_title = clean_stem.replace("_", " ").strip()

    # Chỉ khác None khi mode="deep" phát hiện script gốc đã là hội thoại nhiều
    # người nói (xem nhánh is_deep bên dưới) — lúc đó bỏ qua call_tts() một
    # giọng, render_multivoice() sẽ đọc nguyên văn với dàn giọng tự chọn.
    multi_voice_map: dict[str, str] | None = None
    multi_turns: list[tuple[str, str]] | None = None

    if is_direct:
        script_file = PODCASTS_DIR / f"{clean_stem}_audio_script.txt"
        output_mp3 = PODCASTS_DIR / f"{clean_stem}_audio.mp3"
        if use_existing_script and Path(use_existing_script).exists():
            print(f"📄 Dùng trực tiếp kịch bản có sẵn: {use_existing_script}")
            script = Path(use_existing_script).read_text(encoding="utf-8")
        else:
            clean_body = clean_text_for_tts(content)
            display_title = clean_title.replace("-", " ").title()
            spoken_intro = f"{display_title}.\n\n"
            spoken_outro = f"\n\nCảm ơn các bạn đã lắng nghe bản đọc {display_title}."
            script = spoken_intro + clean_body + spoken_outro
    elif is_deep:
        script_file = PODCASTS_DIR / f"{clean_stem}_podcast_chuyen_sau_script.txt"
        output_mp3 = PODCASTS_DIR / f"{clean_stem}_podcast_chuyen_sau.mp3"
        if use_existing_script and Path(use_existing_script).exists():
            print(f"📄 Dùng trực tiếp kịch bản có sẵn: {use_existing_script}")
            script = Path(use_existing_script).read_text(encoding="utf-8")
        else:
            from ebook_translator.core.speakers import detect_speakers

            # use_llm_segmentation=False: không tốn lượt LLM dò mù ranh giới lượt
            # nói trên văn bản độc thoại bình thường (đa số sách/bài viết). Chỉ
            # nhận multi-speaker qua tín hiệu cấu trúc rẻ tiền (nhãn "Tên:" hoặc
            # marker ">>") có sẵn trong script gốc; suy giới tính vẫn dùng LLM.
            plan = detect_speakers(
                content, video_info={"title": clean_title}, use_llm=True, use_llm_segmentation=False,
            )

            if plan.is_multi:
                from ebook_translator.core.tts import describe_cast, pick_voices_for_cast

                print(
                    f"🗣️ [deep] Script gốc có {len(plan.speakers)} người nói (qua '{plan.source}') "
                    f"— đọc nguyên văn, đã bỏ tên ở đầu lượt, tự động chọn giọng theo giới tính."
                )
                roster = plan.gender_roster()

                # Video có từ 2 giọng nam trở lên: gán thẳng giọng mặc định người
                # dùng đã chọn (target_voice) cho vai khách mời nam đầu tiên, thay
                # vì để pick_voices_for_cast() né nó — giữ đúng bản sắc giọng đọc
                # quen thuộc của kênh cho vai khách mời, các vai nam còn lại mới
                # tự động chọn giọng khác để phân biệt.
                overrides: dict[str, str] = {}
                male_ids = [sid for sid, g in roster.items() if g == "male"]
                if len(male_ids) >= 2:
                    guest_male = next(
                        (s.id for s in plan.speakers if s.role == "guest" and roster.get(s.id) == "male"),
                        None,
                    )
                    if guest_male:
                        overrides[guest_male] = target_voice

                multi_voice_map = pick_voices_for_cast(
                    roster, engine=active_engine, overrides=overrides or None,
                )
                multi_turns = plan.turns
                print(f"🎭 Dàn giọng: {describe_cast(multi_voice_map, active_engine)}")
                # QUAN TRỌNG: script lưu ra phải khớp nguyên văn với audio (không có
                # nhãn tên) — nó được render_short_reel.py dùng làm ground-truth cho
                # Whisper forced alignment khi tạo phụ đề Video Reel; chèn "Tên:" vào
                # đây sẽ làm phụ đề lệch so với lời đọc thật.
                script = "\n\n".join(t for _, t in plan.turns)
            else:
                script = generate_podcast_script(content, book_title=clean_title, voice_code=target_voice, mode="deep", engine=active_engine)
    else:
        script_file = PODCASTS_DIR / f"{clean_stem}_podcast_tinh_gon_script.txt"
        output_mp3 = PODCASTS_DIR / f"{clean_stem}_podcast_tinh_gon.mp3"
        if use_existing_script and Path(use_existing_script).exists():
            print(f"📄 Dùng trực tiếp kịch bản có sẵn: {use_existing_script}")
            script = Path(use_existing_script).read_text(encoding="utf-8")
        else:
            script = generate_podcast_script(content, book_title=clean_title, voice_code=target_voice, mode="quick", engine=active_engine)

    script_file.write_text(script, encoding="utf-8")
    print(f"📝 Đã lưu kịch bản {title_type} tại: {script_file}")

    if script_only:
        print("🛑 Chế độ --script-only: Hoàn tất lưu kịch bản, bỏ qua tổng hợp âm thanh.")
        return script_file

    if multi_voice_map is not None and multi_turns is not None:
        from ebook_translator.core.tts import render_multivoice

        success = render_multivoice(
            turns=multi_turns,
            output_path=output_mp3,
            voice_map=multi_voice_map,
            engine=active_engine,
            speed=speed,
        )
    else:
        success = call_tts(
            text=script,
            output_path=output_mp3,
            voice=target_voice,
            engine=active_engine,
            speed=speed,
            ref_audio=ref_audio,
            fallback=True,
        )

    if success:

        # Tự động trích xuất bìa sách tiếng Anh và nhúng vào file MP3
        try:
            from update_podcast_episode_covers import (
                extract_pdf_cover,
                extract_epub_cover,
                make_square_podcast_artwork,
                embed_cover_to_mp3,
                COVERS_DIR,
            )
            cov_img = None
            if input_path.suffix.lower() == ".pdf":
                cov_img = extract_pdf_cover(input_path)
            elif input_path.suffix.lower() == ".epub":
                cov_img = extract_epub_cover(input_path)

            if cov_img:
                ep_cov_path = COVERS_DIR / f"{clean_stem}.jpg"
                art = make_square_podcast_artwork(cov_img)
                art.save(ep_cov_path, "JPEG", quality=92)
                embed_cover_to_mp3(output_mp3, ep_cov_path)
                print(f"🎨 Đã tạo và nhúng bìa sách tiếng Anh vào MP3: {ep_cov_path.name}")
        except Exception as e:
            print(f"⚠️ Không thể trích xuất bìa sách: {e}")

        # Tự động cập nhật Private RSS Feed cho Apple Podcasts & CarPlay
        try:
            from ebook_translator.core.podcast_rss import update_podcast_feed
            update_podcast_feed()
        except Exception as e:
            print(f"⚠️ Không thể cập nhật Podcast RSS Feed: {e}")

        if send_telegram:
            telegram_script = PROJECT_DIR / "scripts" / "send_to_telegram.py"
            if telegram_script.exists():
                icon = "🎙️" if is_direct else ("🧠🎙️" if mode == "deep" else "⚡🎙️")
                header = f"{icon} <b>{clean_title}</b>"
                try:
                    from ebook_translator.core.tags import generate_topic_tags
                    raw_tags = generate_topic_tags(clean_stem, output_type="")
                    keyword_candidates = [
                        t for t in raw_tags
                        if t.lower() not in ("#podcast", "#audio", "#short", "#dich", "#article", "#shortform", "#kienthuc")
                    ]
                    chosen_kw = keyword_candidates[0] if keyword_candidates else "#kienthuc"
                    if not chosen_kw.startswith("#"):
                        chosen_kw = f"#{chosen_kw}"
                except Exception:
                    chosen_kw = "#kienthuc"
                is_long = (output_mp3.stat().st_size > 3 * 1024 * 1024) or (mode == "deep")
                type_tag = "#podcast" if is_long else "#audio"
                desc_line = f"📝 {type_tag} {chosen_kw}"
                engine_tag = "ZeroTTS" if active_engine == "zerotts" else ("VieNeu" if active_engine == "vieneu" else "Vbee")
                caption = (
                    f"{header}\n"
                    f"🎧 {reader_name} ({engine_tag}, {speed}x)\n"
                    f"{desc_line}"
                )
                subprocess.run([sys.executable, str(telegram_script), str(output_mp3), "--caption", caption, "--title", clean_title, "--performer", reader_name])
        return output_mp3
    return None


def main():
    parser = argparse.ArgumentParser(description="Tạo Podcast audio tóm tắt sách bằng ZeroTTS (mặc định), VieNeu v3 Turbo hoặc Vbee API")
    parser.add_argument("input_file", nargs="?", help="Đường dẫn file tóm tắt (.epub, .md hoặc .txt)")
    parser.add_argument("--mode", choices=["quick", "deep", "direct"], default="quick", help="Loại Audio: quick (Podcast tinh gọn 8-12p), deep (Podcast chuyên sâu 20-30p), hoặc direct (Đọc toàn văn file)")
    parser.add_argument("--deep", action="store_const", dest="mode", const="deep", help="Phím tắt: Tạo Podcast Chuyên Sâu (20-30p)")
    parser.add_argument("--quick", action="store_const", dest="mode", const="quick", help="Phím tắt: Tạo Podcast Tinh Gọn (8-12p)")
    parser.add_argument("--direct", action="store_const", dest="mode", const="direct", help="Phím tắt: Đọc toàn văn trực tiếp file markdown/văn bản")
    parser.add_argument("--engine", choices=["zerotts", "vieneu", "vbee"], default=None, help="Chọn TTS engine (Mặc định: zerotts hoặc cấu hình trong .env)")
    parser.add_argument("--voice", default=None, help="Tên giọng đọc hoặc alias (Mặc định: theo engine trong .env)")
    parser.add_argument("--ref-audio", default=None, help="File âm thanh mẫu (3-8s) để clone giọng tức thì (chỉ VieNeu)")
    parser.add_argument("--speed", type=float, default=1.15, help="Tốc độ đọc (Mặc định: 1.15)")
    parser.add_argument("--telegram", action="store_true", help="Tự động gửi file Podcast sang Telegram khi hoàn thành")
    parser.add_argument("--script-only", action="store_true", help="Chỉ tạo kịch bản Podcast văn bản, không gọi TTS")
    parser.add_argument("--use-existing-script", help="Dùng trực tiếp file script có sẵn thay vì sinh mới bằng LLM")
    parser.add_argument("--list-voices", action="store_true", help="Hiển thị danh sách giọng đọc có sẵn")
    args = parser.parse_args()

    if args.list_voices:
        print_available_voices()
        return

    if not args.input_file:
        parser.print_help()
        sys.exit("\n❌ Vui lòng cung cấp đường dẫn file sách hoặc tóm tắt!")

    input_path = Path(args.input_file)
    if not input_path.exists():
        sys.exit(f"❌ Không tìm thấy file: {input_path}")

    try:
        create_podcast_for_book(
            input_file=input_path,
            voice=args.voice,
            engine=args.engine,
            speed=args.speed,
            ref_audio=args.ref_audio,
            send_telegram=args.telegram,
            mode=args.mode,
            use_existing_script=args.use_existing_script,
            script_only=args.script_only,
        )
    except Exception as e:
        import traceback
        tb_str = traceback.format_exc()
        print(f"\n🚨 [PodcastPipeline] Gặp lỗi nghiêm trọng: {e}\n{tb_str}", file=sys.stderr)
        try:
            sys.path.insert(0, str(PROJECT_DIR / "scripts"))
            from antigravity_healer import heal_error

            def retry():
                print("\n🔄 [PodcastPipeline] Đang chạy lại tạo podcast sau khi Agent sửa lỗi...")
                create_podcast_for_book(
                    input_file=input_path,
                    voice=args.voice,
                    engine=args.engine,
                    speed=args.speed,
                    ref_audio=args.ref_audio,
                    send_telegram=args.telegram,
                    mode=args.mode,
                    use_existing_script=args.use_existing_script,
                    script_only=args.script_only,
                )

            heal_error(
                error=e,
                traceback_str=tb_str,
                failing_file="scripts/generate_podcast.py",
                context_info=f"Input: {input_path.name}, Mode: {args.mode}, Engine: {args.engine or 'default'}",
                retry_fn=retry,
            )
        except Exception as heal_err:
            print(f"⚠️ Không thể gọi Antigravity Healer: {heal_err}", file=sys.stderr)
            raise e


if __name__ == "__main__":
    main()
