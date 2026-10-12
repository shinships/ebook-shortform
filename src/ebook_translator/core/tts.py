"""tts.py — Module trung tâm quản lý Text-to-Speech đa nền tảng (ZeroTTS, VieNeu-TTS, Vbee AIVoice).

Cung cấp:
- ZeroTTS (Mặc định): Chạy real-time trên CPU, 48kHz, WER 1.03%, chuẩn hóa tiếng Việt và code-switching tiếng Anh.
- VieNeu-TTS v3 Turbo: Chạy on-device 48kHz, hỗ trợ Voice Cloning tức thì từ audio mẫu.
- Vbee AIVoice API: Cloud TTS dự phòng.
- Hàm gọi thống nhất call_tts() với cơ chế tự động fallback thông minh giữa các engine.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable

import requests

PROJECT_DIR = Path(__file__).resolve().parent.parent.parent.parent
ENV_PATH = PROJECT_DIR / ".env"
PODCASTS_DIR = PROJECT_DIR / "output" / "podcasts"

# ── 1. Danh mục giọng đọc ZeroTTS (Mặc định - Real-time CPU 48kHz) ──
ZEROTTS_POPULAR_VOICES = {
    "maichi": "HN - Mai Chi (Nữ Bắc, trẻ trung, kể chuyện nhẹ nhàng, thân thiện - Mặc định ZeroTTS)",
    "baotrang": "HN - Bảo Trang (Nữ Bắc, trưởng thành, tin tức, rõ ràng, trung tính)",
    "kimoanh": "HN - Kim Oanh (Nữ Bắc, trung niên, kể chuyện, ấm áp, truyền cảm)",
    "hamy": "HN - Hà My (Nữ Bắc, trẻ trung, hoạt hình, cao, biểu cảm)",
    "giahuy": "HN - Gia Huy (Nam Bắc, trẻ trung, kể chuyện, trầm ấm, tâm tình)",
    "huuduc": "HN - Hữu Đức (Nam Bắc, lớn tuổi, kể chuyện, trầm, điềm đạm)",
    "quangminh": "HN - Quang Minh (Nam Bắc, trẻ trung, tin tức, rõ ràng, dứt khoát)",
    "tiendat": "HN - Tiến Đạt (Nam Bắc, trẻ trung, bình luận, sôi nổi, năng lượng cao)",
}

# ── 2. Danh mục giọng đọc VieNeu-TTS v3 Turbo (On-device 48kHz) ──
VIENEU_POPULAR_VOICES = {
    "Minh Quân": "HN - Minh Quân (Nam Bắc, tự nhiên, sinh động - Mặc định VieNeu)",
    "Thái Sơn": "SG - Thái Sơn (Nam Nam, kể chuyện / audiobook truyền cảm)",
    "Anh Khôi": "HN - Anh Khôi (Nam Bắc, kể chuyện / sách nói trầm ấm)",
    "Quỳnh Anh": "HN - Quỳnh Anh (Nữ Bắc, đọc truyện / diễn cảm sâu lắng)",
    "Ngọc Huyền": "HN - Ngọc Huyền (Nữ Bắc, tự nhiên, phong cách podcast)",
    "Thanh Bình": "HN - Thanh Bình (Nam Bắc, kể chuyện, mạch lạc)",
    "Ngọc Linh": "HN - Ngọc Linh (Nữ Bắc, kể chuyện nhẹ nhàng)",
    "Thục Đoan": "SG - Thục Đoan (Nữ Nam, kể chuyện dịu dàng)",
    "Trúc Ly": "HN - Trúc Ly (Nữ Bắc, tự nhiên, trong trẻo)",
    "Phạm Tuyên": "HN - Phạm Tuyên (Nam Bắc, tự nhiên, gần gũi)",
    "Mỹ Duyên": "SG - Mỹ Duyên (Nữ Nam, đọc truyện ấm áp)",
    "Quang Sơn": "Huế - Quang Sơn (Nam Trung, tự nhiên)",
    "Ngọc Trân": "Huế - Ngọc Trân (Nữ Trung, tự nhiên ngọt ngào)",
    "Đoan Trang": "HN - Đoan Trang (Nữ Bắc, tự nhiên)",
    "Mai Anh": "HN - Mai Anh (Nữ Bắc, phong cách tin tức)",
    "Minh Đức": "HN - Minh Đức (Nam Bắc, phong cách tin tức)",
    "Adam": "SG - Adam (Nam Nam, hiện đại, tự nhiên)",
    "Đức Trí": "SG - Đức Trí (Nam Nam, đọc truyện)",
    "Kim Thanh": "SG - Kim Thanh (Nữ Nam, đọc truyện)",
    "Minh Triết": "SG - Minh Triết (Nam Nam, tin tức)",
    "Thùy Dung": "SG - Thùy Dung (Nữ Nam, tin tức)",
    "Xuân Vĩnh": "HN - Xuân Vĩnh (Nam Bắc, tự nhiên)",
}

# ── 3. Danh mục giọng đọc Vbee AIVoice (Cloud API) ──
VBEE_POPULAR_VOICES = {
    "hn_female_maiphuong_vdts_48k-fhg": "HN - Mai Phương (Nữ Bắc, nhẹ nhàng)",
    "hn_male_manhdung_news_48k-fhg": "HN - Mạnh Dũng (Nam Bắc, thời sự)",
    "hn_female_ngochuyen_full_48k-fhg": "HN - Ngọc Huyền (Nữ Bắc, podcast)",
    "hn_male_thanhlong_talk_48k-fhg": "HN - Thanh Long (Nam Bắc, đàm thoại)",
    "hn_male_phuthang_stor80dt_48k-fhg": "HN - Anh Khôi (Nam Bắc, đọc truyện)",
    "hn_male_minhquan_yt-stable": "HN - Minh Quân (Nam Bắc, trẻ trung)",
    "sg_female_lantrinh_vdts_48k-fhg": "SG - Lan Trinh (Nữ Nam, dịu dàng)",
    "sg_female_thaotrinh_full_48k-fhg": "SG - Thảo Trinh (Nữ Nam, truyền cảm)",
    "sg_male_trungkien_vdts_48k-fhg": "SG - Trung Kiên (Nam Nam, ấm)",
    "sg_male_minhhoang_full_48k-fhg": "SG - Minh Hoàng (Nam Nam, hiện đại)",
    "hue_female_huonggiang_full_48k-fhg": "Huế - Hương Giang (Nữ Huế, ngọt ngào)",
    "hue_male_duyphuong_full_48k-fhg": "Huế - Duy Phương (Nam Huế, sâu lắng)",
}

# Tổng hợp tra cứu
POPULAR_VOICES = {**ZEROTTS_POPULAR_VOICES, **VIENEU_POPULAR_VOICES, **VBEE_POPULAR_VOICES}

# ── 3b. Hồ sơ giọng đọc: giới tính + vùng miền (dùng cho casting đa giọng) ──
# Giới tính/vùng miền hiện chỉ nằm trong chuỗi mô tả tiếng Việt ("Nữ Bắc") hoặc
# tiền tố ID Vbee (hn_female_...). Cả hai đều mong manh, nên khai báo tường minh.
#   gender: "female" | "male"      region: "north" | "south" | "central"
VOICE_PROFILES: dict[str, dict[str, str]] = {
    # ZeroTTS (8 giọng, toàn bộ giọng Bắc)
    "maichi":    {"engine": "zerotts", "gender": "female", "region": "north"},
    "baotrang":  {"engine": "zerotts", "gender": "female", "region": "north"},
    "kimoanh":   {"engine": "zerotts", "gender": "female", "region": "north"},
    "hamy":      {"engine": "zerotts", "gender": "female", "region": "north"},
    "giahuy":    {"engine": "zerotts", "gender": "male",   "region": "north"},
    "huuduc":    {"engine": "zerotts", "gender": "male",   "region": "north"},
    "quangminh": {"engine": "zerotts", "gender": "male",   "region": "north"},
    "tiendat":   {"engine": "zerotts", "gender": "male",   "region": "north"},

    # VieNeu (22 giọng: 11 nam / 11 nữ)
    "Minh Quân":  {"engine": "vieneu", "gender": "male",   "region": "north"},
    "Anh Khôi":   {"engine": "vieneu", "gender": "male",   "region": "north"},
    "Thanh Bình": {"engine": "vieneu", "gender": "male",   "region": "north"},
    "Phạm Tuyên": {"engine": "vieneu", "gender": "male",   "region": "north"},
    "Minh Đức":   {"engine": "vieneu", "gender": "male",   "region": "north"},
    "Xuân Vĩnh":  {"engine": "vieneu", "gender": "male",   "region": "north"},
    "Thái Sơn":   {"engine": "vieneu", "gender": "male",   "region": "south"},
    "Adam":       {"engine": "vieneu", "gender": "male",   "region": "south"},
    "Đức Trí":    {"engine": "vieneu", "gender": "male",   "region": "south"},
    "Minh Triết": {"engine": "vieneu", "gender": "male",   "region": "south"},
    "Quang Sơn":  {"engine": "vieneu", "gender": "male",   "region": "central"},
    "Quỳnh Anh":  {"engine": "vieneu", "gender": "female", "region": "north"},
    "Ngọc Huyền": {"engine": "vieneu", "gender": "female", "region": "north"},
    "Ngọc Linh":  {"engine": "vieneu", "gender": "female", "region": "north"},
    "Trúc Ly":    {"engine": "vieneu", "gender": "female", "region": "north"},
    "Đoan Trang": {"engine": "vieneu", "gender": "female", "region": "north"},
    "Mai Anh":    {"engine": "vieneu", "gender": "female", "region": "north"},
    "Thục Đoan":  {"engine": "vieneu", "gender": "female", "region": "south"},
    "Mỹ Duyên":   {"engine": "vieneu", "gender": "female", "region": "south"},
    "Kim Thanh":  {"engine": "vieneu", "gender": "female", "region": "south"},
    "Thùy Dung":  {"engine": "vieneu", "gender": "female", "region": "south"},
    "Ngọc Trân":  {"engine": "vieneu", "gender": "female", "region": "central"},

    # Vbee (12 giọng: 7 nam / 5 nữ)
    "hn_female_maiphuong_vdts_48k-fhg":   {"engine": "vbee", "gender": "female", "region": "north"},
    "hn_female_ngochuyen_full_48k-fhg":   {"engine": "vbee", "gender": "female", "region": "north"},
    "sg_female_lantrinh_vdts_48k-fhg":    {"engine": "vbee", "gender": "female", "region": "south"},
    "sg_female_thaotrinh_full_48k-fhg":   {"engine": "vbee", "gender": "female", "region": "south"},
    "hue_female_huonggiang_full_48k-fhg": {"engine": "vbee", "gender": "female", "region": "central"},
    "hn_male_manhdung_news_48k-fhg":      {"engine": "vbee", "gender": "male",   "region": "north"},
    "hn_male_thanhlong_talk_48k-fhg":     {"engine": "vbee", "gender": "male",   "region": "north"},
    "hn_male_phuthang_stor80dt_48k-fhg":  {"engine": "vbee", "gender": "male",   "region": "north"},
    "hn_male_minhquan_yt-stable":         {"engine": "vbee", "gender": "male",   "region": "north"},
    "sg_male_trungkien_vdts_48k-fhg":     {"engine": "vbee", "gender": "male",   "region": "south"},
    "sg_male_minhhoang_full_48k-fhg":     {"engine": "vbee", "gender": "male",   "region": "south"},
    "hue_male_duyphuong_full_48k-fhg":    {"engine": "vbee", "gender": "male",   "region": "central"},
}

# Giọng có trong catalogue nhưng chưa khai báo hồ sơ (cảnh báo mềm, không raise
# lúc import vì module này được import ở khắp nơi kể cả CLI).
_UNPROFILED_VOICES = sorted(set(POPULAR_VOICES) - set(VOICE_PROFILES))

# ── 3c. Thứ tự ưu tiên khi phân vai giọng đọc ──
# Xếp theo ĐỘ KHÁC BIỆT ÂM SẮC, không theo bảng chữ cái: hai phần tử đầu mỗi danh
# sách là cặp nghe khác nhau rõ nhất, nên cast 2 người là tối ưu mà không cần
# xử lý đặc biệt. Cặp nam vieneu (Minh Quân + Anh Khôi) trùng đúng cặp đã chọn
# tay trong scripts/build_dual_host_podcast.py.
CASTING_ORDER: dict[str, dict[str, list[str]]] = {
    "vieneu": {
        "male":   ["Minh Quân", "Anh Khôi", "Thái Sơn", "Thanh Bình", "Minh Đức",
                   "Phạm Tuyên", "Xuân Vĩnh", "Adam", "Đức Trí", "Minh Triết", "Quang Sơn"],
        "female": ["Ngọc Huyền", "Quỳnh Anh", "Thục Đoan", "Trúc Ly", "Ngọc Linh",
                   "Mai Anh", "Đoan Trang", "Mỹ Duyên", "Kim Thanh", "Thùy Dung", "Ngọc Trân"],
    },
    "zerotts": {
        "male":   ["giahuy", "quangminh", "huuduc", "tiendat"],
        "female": ["maichi", "baotrang", "kimoanh", "hamy"],
    },
    "vbee": {
        "male":   ["hn_male_minhquan_yt-stable", "hn_male_phuthang_stor80dt_48k-fhg",
                   "hn_male_manhdung_news_48k-fhg", "hn_male_thanhlong_talk_48k-fhg",
                   "sg_male_trungkien_vdts_48k-fhg", "sg_male_minhhoang_full_48k-fhg",
                   "hue_male_duyphuong_full_48k-fhg"],
        "female": ["hn_female_ngochuyen_full_48k-fhg", "hn_female_maiphuong_vdts_48k-fhg",
                   "sg_female_thaotrinh_full_48k-fhg", "sg_female_lantrinh_vdts_48k-fhg",
                   "hue_female_huonggiang_full_48k-fhg"],
    },
}

# ⚠️ "nam" vừa nghĩa là male (giới tính) vừa là miền Nam (vùng). Đây là lý do
# giới tính và vùng miền PHẢI có hai bảng alias tách biệt và không bao giờ được
# suy ra từ cùng một trường free-text.
_GENDER_ALIASES = {
    "female": "female", "f": "female", "nu": "female", "nữ": "female",
    "nu gioi": "female", "nữ giới": "female", "woman": "female", "w": "female",
    "male": "male", "m": "male", "nam": "male",
    "nam gioi": "male", "nam giới": "male", "man": "male",
}

_REGION_ALIASES = {
    "north": "north", "bac": "north", "bắc": "north", "hn": "north", "hanoi": "north",
    "south": "south", "sg": "south", "saigon": "south", "hcm": "south",
    "central": "central", "trung": "central", "hue": "central", "huế": "central",
}

# ── 4. Bảng bí danh (Aliases) nhận diện giọng đọc linh hoạt ──
VOICE_ALIASES = {
    # ZeroTTS Aliases
    "maichi": "maichi",
    "mai chi": "maichi",
    "baotrang": "baotrang",
    "bảo trang": "baotrang",
    "bao trang": "baotrang",
    "kimoanh": "kimoanh",
    "kim oanh": "kimoanh",
    "hamy": "hamy",
    "hà my": "hamy",
    "ha my": "hamy",
    "giahuy": "giahuy",
    "gia huy": "giahuy",
    "huuduc": "huuduc",
    "hữu đức": "huuduc",
    "huu duc": "huuduc",
    "quangminh": "quangminh",
    "quang minh": "quangminh",
    "tiendat": "tiendat",
    "tiến đạt": "tiendat",
    "tien dat": "tiendat",

    # VieNeu Aliases
    "minhquan": "Minh Quân",
    "minh quân": "Minh Quân",
    "thaison": "Thái Sơn",
    "thái sơn": "Thái Sơn",
    "anhkhoi": "Anh Khôi",
    "anh khôi": "Anh Khôi",
    "quynhanh": "Quỳnh Anh",
    "quỳnh anh": "Quỳnh Anh",
    "ngochuyen": "Ngọc Huyền",
    "ngọc huyền": "Ngọc Huyền",
    "thanhbinh": "Thanh Bình",
    "thanh bình": "Thanh Bình",
    "ngoclinh": "Ngọc Linh",
    "ngọc linh": "Ngọc Linh",
    "thucdoan": "Thục Đoan",
    "thục đoan": "Thục Đoan",
    "trucly": "Trúc Ly",
    "trúc ly": "Trúc Ly",
    "phamtuyen": "Phạm Tuyên",
    "phạm tuyên": "Phạm Tuyên",
    "myduyen": "Mỹ Duyên",
    "mỹ duyên": "Mỹ Duyên",
    "quangson": "Quang Sơn",
    "quang sơn": "Quang Sơn",
    "ngoctran": "Ngọc Trân",
    "ngọc trân": "Ngọc Trân",
    "doantrang": "Đoan Trang",
    "đoan trang": "Đoan Trang",
    "maianh": "Mai Anh",
    "mai anh": "Mai Anh",
    "minhduc": "Minh Đức",
    "minh đức": "Minh Đức",
    "adam": "Adam",
    "xuanvinh": "Xuân Vĩnh",
    "xuân vĩnh": "Xuân Vĩnh",

    # Vbee Aliases
    "maiphuong": "hn_female_maiphuong_vdts_48k-fhg",
    "mai phương": "hn_female_maiphuong_vdts_48k-fhg",
    "manhdung": "hn_male_manhdung_news_48k-fhg",
    "mạnh dũng": "hn_male_manhdung_news_48k-fhg",
    "thanhlong": "hn_male_thanhlong_talk_48k-fhg",
    "thanh long": "hn_male_thanhlong_talk_48k-fhg",
    "lantrinh": "sg_female_lantrinh_vdts_48k-fhg",
    "lan trinh": "sg_female_lantrinh_vdts_48k-fhg",
    "thaotrinh": "sg_female_thaotrinh_full_48k-fhg",
    "thảo trinh": "sg_female_thaotrinh_full_48k-fhg",
    "trungkien": "sg_male_trungkien_vdts_48k-fhg",
    "trung kiên": "sg_male_trungkien_vdts_48k-fhg",
    "minhhoang": "sg_male_minhhoang_full_48k-fhg",
    "minh hoàng": "sg_male_minhhoang_full_48k-fhg",
    "huonggiang": "hue_female_huonggiang_full_48k-fhg",
    "hương giang": "hue_female_huonggiang_full_48k-fhg",
    "duyphuong": "hue_male_duyphuong_full_48k-fhg",
    "duy phương": "hue_male_duyphuong_full_48k-fhg",
}

# ── 5. Mapping tên người đọc thân thiện (Reader Name) ──
VOICE_TO_READER_NAME = {
    # ZeroTTS
    "maichi": "Mai Chi",
    "baotrang": "Bảo Trang",
    "kimoanh": "Kim Oanh",
    "hamy": "Hà My",
    "giahuy": "Gia Huy",
    "huuduc": "Hữu Đức",
    "quangminh": "Quang Minh",
    "tiendat": "Tiến Đạt",

    # VieNeu
    "Minh Quân": "Minh Quân",
    "Thái Sơn": "Thái Sơn",
    "Anh Khôi": "Anh Khôi",
    "Quỳnh Anh": "Quỳnh Anh",
    "Ngọc Huyền": "Ngọc Huyền",
    "Thanh Bình": "Thanh Bình",
    "Ngọc Linh": "Ngọc Linh",
    "Thục Đoan": "Thục Đoan",
    "Trúc Ly": "Trúc Ly",
    "Phạm Tuyên": "Phạm Tuyên",
    "Mỹ Duyên": "Mỹ Duyên",
    "Quang Sơn": "Quang Sơn",
    "Ngọc Trân": "Ngọc Trân",
    "Đoan Trang": "Đoan Trang",
    "Mai Anh": "Mai Anh",
    "Minh Đức": "Minh Đức",
    "Adam": "Adam",
    "Đức Trí": "Đức Trí",
    "Kim Thanh": "Kim Thanh",
    "Minh Triết": "Minh Triết",
    "Thùy Dung": "Thùy Dung",
    "Xuân Vĩnh": "Xuân Vĩnh",

    # Vbee
    "hn_female_maiphuong_vdts_48k-fhg": "Mai Phương",
    "hn_male_manhdung_news_48k-fhg": "Mạnh Dũng",
    "hn_female_ngochuyen_full_48k-fhg": "Ngọc Huyền",
    "hn_male_thanhlong_talk_48k-fhg": "Thanh Long",
    "hn_male_phuthang_stor80dt_48k-fhg": "Anh Khôi",
    "hn_male_minhquan_yt-stable": "Minh Quân",
    "sg_female_lantrinh_vdts_48k-fhg": "Lan Trinh",
    "sg_female_thaotrinh_full_48k-fhg": "Thảo Trinh",
    "sg_male_trungkien_vdts_48k-fhg": "Trung Kiên",
    "sg_male_minhhoang_full_48k-fhg": "Minh Hoàng",
    "hue_female_huonggiang_full_48k-fhg": "Hương Giang",
    "hue_male_duyphuong_full_48k-fhg": "Duy Phương",
}

DEFAULT_FALLBACK_VOICE_ZEROTTS = "maichi"
DEFAULT_FALLBACK_VOICE_VIENEU = "Minh Quân"
DEFAULT_FALLBACK_VOICE_VBEE = "hn_female_maiphuong_vdts_48k-fhg"

VBEE_TTS_URL = "https://vbee.vn/api/v1/tts"

# ── Hằng số ước lượng thời lượng đọc (ĐO từ 40 tập thật trong output/podcasts/) ──
# Phép đo: median 21.39 ký tự/giây ở atempo 1.15 (p10 19.64 / p90 21.96, mono 192kbps)
#   => chuẩn hóa về 1.0x: 21.39 / 1.15 ≈ 18.6 ký tự/giây
# Chạy lại scripts/calibrate_tts_speed.py khi đổi engine hoặc đổi speed mặc định.
VI_CHARS_PER_SEC_1X: dict[str, float] = {
    "vieneu": 18.6,
    "zerotts": 18.6,
    "vbee": 15.5,   # đo từ 3 tập Vbee 128kbps: 17.57 / 17.71 / 18.71 ch/s @1.15x
}
DEFAULT_VI_CHARS_PER_SEC_1X = 18.6

# Ảnh bìa nhúng ID3: median 240KB, max 377KB trên 62 file -> chừa 512KB cho chắc.
MP3_ID3_OVERHEAD_BYTES = 512 * 1024

# Telegram Bot API giới hạn 50MB khi gửi file; chừa biên cho multipart overhead.
TELEGRAM_MAX_UPLOAD_BYTES = 49 * 1024 * 1024

# Singleton cache cho model ZeroTTS / VieNeu
_zerotts_model = None
_vieneu_model = None


def load_env(path: Path = ENV_PATH) -> dict[str, str]:
    """Đọc file .env an toàn."""
    env = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def get_default_engine() -> str:
    """Xác định TTS engine mặc định: zerotts (ưu tiên), vieneu hoặc vbee."""
    env = load_env(ENV_PATH)
    engine = os.environ.get("TTS_ENGINE") or env.get("TTS_ENGINE") or "zerotts"
    return engine.lower().strip()


def resolve_voice_code(voice_input: str | None = None, engine: str | None = None) -> str:
    """Xác định mã giọng đọc chuẩn theo từng engine từ tên trực tiếp, alias hoặc .env."""
    # Nếu không truyền engine, cố gắng suy luận engine từ voice_input nếu có
    if not engine and voice_input:
        raw_check = str(voice_input).strip()
        if raw_check in ZEROTTS_POPULAR_VOICES:
            engine = "zerotts"
        elif raw_check in VIENEU_POPULAR_VOICES:
            engine = "vieneu"
        elif raw_check in VBEE_POPULAR_VOICES:
            engine = "vbee"
        else:
            norm_check = raw_check.lower().replace(" ", "").replace("_", "").replace("-", "")
            for alias, code in VOICE_ALIASES.items():
                alias_norm = alias.replace(" ", "").replace("_", "").replace("-", "")
                if norm_check == alias_norm or norm_check in alias_norm or alias_norm in norm_check:
                    if code in ZEROTTS_POPULAR_VOICES:
                        engine = "zerotts"
                        break
                    elif code in VIENEU_POPULAR_VOICES:
                        engine = "vieneu"
                        break
                    elif code in VBEE_POPULAR_VOICES:
                        engine = "vbee"
                        break

    if not engine:
        engine = get_default_engine()
    engine = engine.lower().strip()

    env = load_env(ENV_PATH)
    if not voice_input:
        if engine == "zerotts":
            voice_input = os.environ.get("ZEROTTS_VOICE") or env.get("ZEROTTS_VOICE") or DEFAULT_FALLBACK_VOICE_ZEROTTS
        elif engine == "vbee":
            voice_input = os.environ.get("VBEE_VOICE") or env.get("VBEE_VOICE") or DEFAULT_FALLBACK_VOICE_VBEE
        else:
            voice_input = os.environ.get("VIENEU_VOICE") or env.get("VIENEU_VOICE") or DEFAULT_FALLBACK_VOICE_VIENEU

    raw = str(voice_input).strip()
    if engine == "zerotts" and raw in ZEROTTS_POPULAR_VOICES:
        return raw
    if engine == "vieneu" and raw in VIENEU_POPULAR_VOICES:
        return raw
    if engine == "vbee" and raw in VBEE_POPULAR_VOICES:
        return raw

    norm = raw.lower().replace(" ", "").replace("_", "").replace("-", "")
    for alias, code in VOICE_ALIASES.items():
        alias_norm = alias.replace(" ", "").replace("_", "").replace("-", "")
        if norm == alias_norm:
            # Kiểm tra xem code có tương thích engine không
            if engine == "zerotts" and code in ZEROTTS_POPULAR_VOICES:
                return code
            elif engine == "vieneu" and code in VIENEU_POPULAR_VOICES:
                return code
            elif engine == "vbee" and code in VBEE_POPULAR_VOICES:
                return code

    # Tìm kiếm gần đúng trong alias
    for alias, code in VOICE_ALIASES.items():
        alias_norm = alias.replace(" ", "").replace("_", "").replace("-", "")
        if norm in alias_norm or alias_norm in norm:
            if engine == "zerotts" and code in ZEROTTS_POPULAR_VOICES:
                return code
            elif engine == "vieneu" and code in VIENEU_POPULAR_VOICES:
                return code
            elif engine == "vbee" and code in VBEE_POPULAR_VOICES:
                return code

    # Fallback mặc định theo engine
    if engine == "zerotts":
        return DEFAULT_FALLBACK_VOICE_ZEROTTS
    elif engine == "vbee":
        return DEFAULT_FALLBACK_VOICE_VBEE
    else:
        return DEFAULT_FALLBACK_VOICE_VIENEU


def get_reader_name(voice_code: str | None = None, engine: str | None = None) -> str:
    """Lấy tên người đọc thân thiện (ví dụ: Mai Chi, Minh Quân, Thái Sơn)."""
    if not voice_code:
        target_code = resolve_voice_code(None, engine=engine)
        return VOICE_TO_READER_NAME.get(target_code, target_code)

    raw = str(voice_code).strip()
    if raw in VOICE_TO_READER_NAME:
        if not engine:
            return VOICE_TO_READER_NAME[raw]
        eng = engine.lower().strip()
        if (eng == "zerotts" and raw in ZEROTTS_POPULAR_VOICES) or \
           (eng == "vieneu" and raw in VIENEU_POPULAR_VOICES) or \
           (eng == "vbee" and raw in VBEE_POPULAR_VOICES):
            return VOICE_TO_READER_NAME[raw]

    target_code = resolve_voice_code(raw, engine=engine)
    return VOICE_TO_READER_NAME.get(target_code, target_code)


# ── 5b. Phân vai giọng đọc theo giới tính (casting đa giọng) ──

def normalize_gender(value: str | None) -> str | None:
    """Chuẩn hóa nhãn giới tính về 'female' | 'male' (None nếu không nhận ra)."""
    if not value:
        return None
    return _GENDER_ALIASES.get(str(value).strip().lower())


def normalize_region(value: str | None) -> str | None:
    """Chuẩn hóa nhãn vùng miền về 'north' | 'south' | 'central'."""
    if not value:
        return None
    return _REGION_ALIASES.get(str(value).strip().lower())


def _profile(voice_code: str | None, engine: str | None = None) -> dict[str, str] | None:
    """Tra hồ sơ giọng. Chỉ fuzzy-resolve khi tra trực tiếp không ra."""
    if not voice_code:
        return None
    raw = str(voice_code).strip()
    if raw in VOICE_PROFILES:
        return VOICE_PROFILES[raw]
    resolved = resolve_voice_code(raw, engine=engine)
    return VOICE_PROFILES.get(resolved)


def voice_gender(voice_code: str | None, engine: str | None = None) -> str | None:
    """Trả về 'female' | 'male' cho một mã giọng (None nếu chưa khai báo hồ sơ)."""
    prof = _profile(voice_code, engine)
    return prof["gender"] if prof else None


def voice_region(voice_code: str | None, engine: str | None = None) -> str | None:
    """Trả về 'north' | 'south' | 'central' cho một mã giọng."""
    prof = _profile(voice_code, engine)
    return prof["region"] if prof else None


def list_voices_by_gender(
    engine: str,
    gender: str,
    region: str | None = None,
) -> list[str]:
    """Danh sách mã giọng theo engine + giới tính, ưu tiên giọng cùng vùng miền lên đầu.

    Hoàn toàn tất định: giữ nguyên thứ tự CASTING_ORDER, chỉ ổn định-sắp lại để
    các giọng đúng vùng miền đứng trước. Không dùng set() hay random.
    """
    eng = (engine or "").lower().strip()
    gen = normalize_gender(gender) or "female"
    pool = list(CASTING_ORDER.get(eng, {}).get(gen, []))
    reg = normalize_region(region)
    if not reg:
        return pool
    same = [v for v in pool if VOICE_PROFILES.get(v, {}).get("region") == reg]
    other = [v for v in pool if VOICE_PROFILES.get(v, {}).get("region") != reg]
    return same + other


def _normalize_roster(roster) -> list[tuple[str, str, str | None]]:
    """Chuẩn hóa roster về [(speaker_id, gender, region|None)] giữ nguyên thứ tự khai báo."""
    items: list[tuple[str, str, str | None]] = []
    if isinstance(roster, dict):
        pairs = list(roster.items())
    else:
        pairs = list(roster or [])

    for entry in pairs:
        if isinstance(entry, dict):
            sid = str(entry.get("id") or entry.get("speaker") or entry.get("name") or "")
            gender = normalize_gender(entry.get("gender"))
            region = normalize_region(entry.get("region"))
        else:
            sid, raw_gender = entry[0], entry[1]
            sid = str(sid)
            gender = normalize_gender(raw_gender)
            region = None
        if not sid:
            continue
        items.append((sid, gender or "male", region))
    return items


def pick_voices_for_cast(
    roster,
    engine: str | None = None,
    host_voice: str | None = None,
    prefer_region: str | None = None,
    overrides: dict[str, str] | None = None,
) -> dict[str, str]:
    """Phân vai giọng đọc cho từng người nói.

    roster chấp nhận 3 dạng:
      - {"MC": "nam", "GUEST": "nữ"}
      - [("MC", "male"), ("GUEST", "female")]
      - [{"id": "MC", "gender": "male", "region": "north"}, ...]

    Bảo đảm: mỗi người một giọng khác nhau, đúng giới tính, không trùng host_voice,
    ưu tiên cùng vùng miền với host, và TẤT ĐỊNH (cùng input → cùng output).
    """
    eng = (engine or get_default_engine()).lower().strip()
    entries = _normalize_roster(roster)

    reserved: set[str] = set()
    host_code: str | None = None
    if host_voice:
        host_code = resolve_voice_code(host_voice, engine=eng)
        reserved.add(host_code)
        prefer_region = prefer_region or voice_region(host_code, eng)
    prefer_region = normalize_region(prefer_region)

    assigned: dict[str, str] = {}

    # 1. Chỉ định thủ công của người dùng luôn thắng, kể cả khi trái giới tính suy đoán.
    for sid, code in (overrides or {}).items():
        picked = resolve_voice_code(code, engine=eng)
        assigned[str(sid)] = picked
        reserved.add(picked)
        declared = next((g for s, g, _ in entries if s == str(sid)), None)
        actual = voice_gender(picked, eng)
        if declared and actual and declared != actual:
            print(
                f"⚠️ [casting] '{sid}' được chỉ định giọng {get_reader_name(picked, eng)} "
                f"({actual}) trái với giới tính suy đoán ({declared}). Tôn trọng lựa chọn thủ công.",
                file=sys.stderr,
            )

    # 2. Phân vai phần còn lại theo đúng thứ tự khai báo (đảm bảo tất định).
    gender_seen: dict[str, int] = {}
    for sid, gender, region in entries:
        idx = gender_seen.get(gender, 0)
        gender_seen[gender] = idx + 1
        if sid in assigned:
            continue

        ordered = list_voices_by_gender(eng, gender, region or prefer_region)
        free = [v for v in ordered if v not in reserved]

        if free:
            picked = free[0]
        elif [v for v in ordered if v != host_code]:
            # Tầng 1 — xoay vòng trong cùng giới tính (chỉ chạm tới khi số người nói
            # cùng giới vượt số giọng có sẵn: >11 với vieneu, >4 với zerotts).
            # Loại host_code khỏi vòng xoay để giọng dẫn luôn còn phân biệt được.
            recycle = [v for v in ordered if v != host_code]
            picked = recycle[idx % len(recycle)]
            print(
                f"⚠️ [casting] Hết giọng {gender} riêng biệt cho engine '{eng}'; "
                f"'{sid}' dùng lại giọng {get_reader_name(picked, eng)}.",
                file=sys.stderr,
            )
        else:
            # Tầng 2 — engine không có giọng nào thuộc giới tính này.
            opposite = "male" if gender == "female" else "female"
            alt = [v for v in list_voices_by_gender(eng, opposite, prefer_region) if v not in reserved]
            if alt:
                picked = alt[0]
                print(
                    f"⚠️ [casting] Engine '{eng}' không có giọng {gender}; "
                    f"'{sid}' phải dùng giọng {opposite} ({get_reader_name(picked, eng)}).",
                    file=sys.stderr,
                )
            else:
                # Tầng 3 — quay về giọng mặc định của engine.
                picked = resolve_voice_code(None, engine=eng)
                print(f"⚠️ [casting] '{sid}' quay về giọng mặc định của '{eng}'.", file=sys.stderr)

        assigned[sid] = picked
        reserved.add(picked)

    return assigned


def assign_overflow_voices(
    turns: list[tuple[str, str]],
    voice_map: dict[str, str],
    engine: str | None = None,
    reserved: set[str] | None = None,
) -> dict[str, str]:
    """Khi nhiều vai buộc phải dùng chung giọng (hết giọng riêng), chọn giọng dùng
    lại sao cho hai lượt KỀ NHAU ít khi trùng giọng nhất.

    Vai nói nhiều nhất (theo số ký tự) giữ giọng đã gán; các vai trùng giọng còn
    lại được chọn trong cùng giới tính, tránh giọng của những người hay nói ngay
    trước/sau mình. Kết quả tất định.
    """
    eng = (engine or get_default_engine()).lower().strip()
    reserved = {resolve_voice_code(v, engine=eng) for v in (reserved or set())}
    chars: dict[str, int] = {}
    for sid, text in turns:
        chars[sid] = chars.get(sid, 0) + len(text)
    order = sorted((sid for sid in voice_map if sid in chars), key=lambda s: (-chars[s], s))

    # Đếm số lần hai vai nói kề nhau.
    adjacency: dict[str, dict[str, int]] = {}
    for (a, _), (b, _) in zip(turns, turns[1:]):
        if a != b:
            adjacency.setdefault(a, {})[b] = adjacency.setdefault(a, {}).get(b, 0) + 1
            adjacency.setdefault(b, {})[a] = adjacency.setdefault(b, {}).get(a, 0) + 1

    out = dict(voice_map)
    owner: dict[str, str] = {}
    for sid in order:
        voice = out[sid]
        if voice not in owner:
            owner[voice] = sid
            continue
        gender = voice_gender(voice, eng) or "male"
        pool = [v for v in CASTING_ORDER.get(eng, {}).get(gender, []) if v not in reserved] or [voice]
        usage = {v: sum(1 for x in out.values() if x == v) for v in pool}

        def conflict(candidate: str) -> tuple[int, int, int]:
            clash = sum(n for nb, n in adjacency.get(sid, {}).items() if out.get(nb) == candidate)
            return (clash, usage[candidate], pool.index(candidate))

        out[sid] = min(pool, key=conflict)
        owner.setdefault(out[sid], sid)
    return out


def describe_cast(voice_map: dict[str, str], engine: str | None = None) -> str:
    """Mô tả dàn giọng để in log / show notes: 'MC → Anh Khôi (Nam Bắc)'."""
    eng = (engine or get_default_engine()).lower().strip()
    _GENDER_VI = {"female": "Nữ", "male": "Nam"}
    _REGION_VI = {"north": "Bắc", "south": "Nam", "central": "Trung"}
    parts = []
    for sid, code in voice_map.items():
        name = get_reader_name(code, eng)
        prof = _profile(code, eng)
        if prof:
            tag = f" ({_GENDER_VI.get(prof['gender'], '?')} {_REGION_VI.get(prof['region'], '?')})"
        else:
            tag = ""
        parts.append(f"{sid} → {name}{tag}")
    return " · ".join(parts)


def sanitize_repetitions(text: str) -> str:
    """Loại bỏ hiện tượng lặp từ/cụm từ kéo dài (repetition loop/hallucination) do LLM sinh ra."""
    if not text:
        return ""
    # 1. Khử lặp từ đơn lẻ liên tiếp quá 2 lần (ví dụ: "dằn dằn dằn dằn..." -> "dằn")
    pattern_word = re.compile(r"(\b\w+\b)(?:\s+\1\b){2,}", re.IGNORECASE | re.UNICODE)
    text = pattern_word.sub(r"\1", text)

    # 2. Khử lặp cụm từ (2-8 từ) liên tiếp quá 2 lần
    pattern_phrase = re.compile(r"(\b(?:\w+\s+){1,7}\w+\b)(?:\s*[,.;:!?]?\s*\1\b){2,}", re.IGNORECASE | re.UNICODE)
    text = pattern_phrase.sub(r"\1", text)

    return text


def split_text_into_sentences(text: str, max_chars: int = 220) -> list[str]:
    """Cắt văn bản thành các câu / phân đoạn ngắn vừa vặn cho bộ suy luận TTS.

    max_chars=220 là cố ý: `V3TurboVieNeuTTS.infer()` có `max_chars=256` riêng của
    nó, nên cắt trước ở 220 bảo đảm một câu = một lần infer và giữ quyền kiểm soát
    khoảng lặng ở phía chúng ta.
    """
    raw_sentences = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    chunks: list[str] = []
    for s in raw_sentences:
        s = s.strip()
        if not s:
            continue
        if len(s) <= max_chars:
            chunks.append(s)
            continue
        # Câu quá dài: cắt tiếp theo dấu phẩy / chấm phẩy / gạch ngang
        sub_parts = re.split(r"(?<=[,;:—])\s+", s)
        cur = ""
        for part in sub_parts:
            if len(cur) + len(part) + 1 <= max_chars:
                cur = f"{cur} {part}".strip()
            else:
                if cur:
                    chunks.append(cur)
                cur = part.strip()
        if cur:
            chunks.append(cur)
    return chunks


def _segment_for_engine(text: str, engine: str, max_chars: int = 220) -> list[str]:
    """Phân đoạn văn bản theo bộ chunker phù hợp với từng engine.

    ZeroTTS dùng bộ chunker riêng (normalize_vi_text + chunk_text 15s) để giữ
    nguyên hành vi của call_zerotts_tts; các engine khác dùng split_text_into_sentences.
    """
    if engine != "zerotts":
        return split_text_into_sentences(text, max_chars=max_chars)

    # Import tại chỗ: các hàm này KHÔNG có ở scope module. Trước đây thiếu import
    # nên NameError bị nuốt và mỗi lượt thoại đi vào TTS nguyên khối, chưa chuẩn hoá.
    try:
        from zerotts import normalize_vi_text
        from zerotts.chunking import chunk_text, clean_segment_punctuation, normalize_punctuation
    except ImportError:
        print("⚠️ [zerotts] Thiếu bộ chuẩn hoá/chunker, cắt câu theo dấu chấm.", file=sys.stderr)
        return split_text_into_sentences(text, max_chars=max_chars)

    try:
        norm_text = normalize_vi_text(text)
    except Exception as e:
        print(f"⚠️ [zerotts] Chuẩn hoá văn bản lỗi: {e}", file=sys.stderr)
        norm_text = text
    try:
        segments = [
            clean_segment_punctuation(s)
            for s in chunk_text(normalize_punctuation(norm_text), max_chunk_sec=15.0)
        ]
        segments = [s for s in segments if s.strip()]
    except Exception as e:
        print(f"⚠️ [zerotts] Chunker lỗi: {e}, cắt câu theo dấu chấm.", file=sys.stderr)
        segments = split_text_into_sentences(norm_text, max_chars=max_chars)
    return segments or [norm_text]


def _atempo_filter(speed: float) -> str | None:
    """Chuỗi filter atempo cho ffmpeg. atempo chỉ nhận 0.5–2.0 nên phải xâu chuỗi."""
    if abs(speed - 1.0) <= 0.01:
        return None
    factors: list[float] = []
    remaining = float(speed)
    while remaining > 2.0:
        factors.append(2.0)
        remaining /= 2.0
    while remaining < 0.5:
        factors.append(0.5)
        remaining /= 0.5
    factors.append(remaining)
    return ",".join(f"atempo={f:g}" for f in factors)


# ── Làm sạch văn bản trước TTS ──

# Nhãn âm thanh của phụ đề YouTube ([Music], [tiếng cười]...). Nếu lọt vào kịch
# bản, TTS sẽ đọc to chúng lên. Chỉ xoá ngoặc vuông chứa từ khoá âm thanh, không
# đụng tới các ngoặc vuông khác.
_CAPTION_CUE_WORDS = (
    r"music|musique|applause|laughter|laughs?|laughing|cheering|cheers|inaudible|"
    r"crosstalk|silence|noise|sighs?|coughs?|chuckles?|background|"
    r"âm\s*nhạc|nhạc(?:\s*nền)?|tiếng\s*\w+|vỗ\s*tay|cười|im\s*lặng|"
    r"không\s*nghe\s*rõ|ồn\s*ào|reo\s*hò"
)
_CAPTION_TAG_RE = re.compile(
    rf"\[\s*(?:{_CAPTION_CUE_WORDS})(?:[^\]\n]{{0,40}})\]", re.IGNORECASE
)


def strip_caption_tags(text: str) -> str:
    """Xoá nhãn âm thanh của phụ đề ([Music], [tiếng nhạc], ♪...) khỏi văn bản."""
    if not text:
        return ""
    text = _CAPTION_TAG_RE.sub("", text)
    text = text.replace("♪", "").replace("♫", "")
    text = re.sub(r"[ \t]{2,}", " ", text)
    return re.sub(r" +([,.!?;:])", r"\1", text)


# Các ký hiệu mà bộ chuẩn hoá của engine đọc sai (đo trên zerotts.normalize_vi_text:
# "10x" → "mười x", "$5M" → "$năm M", "vs"/"R&D"/"e.g." giữ nguyên). Viết acronym
# (AI, CEO...) thì để engine tự xử lý vì cách đọc tuỳ giọng/engine.
_MONEY_SCALE = {"k": "nghìn", "thousand": "nghìn", "m": "triệu", "million": "triệu",
                "b": "tỷ", "bn": "tỷ", "billion": "tỷ", "t": "nghìn tỷ", "trillion": "nghìn tỷ"}
def _vi_decimal(num: str) -> str:
    """'2.5' (kiểu Anh) → '2,5' để engine đọc "hai phẩy năm", không phải "hai chấm năm"."""
    return re.sub(r"^(\d+)\.(\d{1,2})$", r"\1,\2", num)


# VieNeu hiểu hậu tố p sát số là "phút"; chỉ mở rộng token độ phân giải video.
# Không thay mã định danh, đường dẫn, URL hay cách viết thời lượng 10p.
_RESOLUTION_P_RE = re.compile(
    r"(?<![\w./:\-=?&#])(?:240|360|480|540|576|720|1080|1440|2160|4320)[pP](?![\w/\-])"
)


def _speak_resolution(match: re.Match) -> str:
    return f"{match.group()[:-1]} pi"


_PRONUNCIATION_RULES: list[tuple[re.Pattern, object]] = [
    (_RESOLUTION_P_RE, _speak_resolution),
    (re.compile(r"\$\s?(\d+(?:[.,]\d+)?)\s?(k|m|bn|b|t|thousand|million|billion|trillion)\b", re.IGNORECASE),
     lambda m: f"{_vi_decimal(m.group(1))} {_MONEY_SCALE[m.group(2).lower()]} đô la"),
    (re.compile(r"\$\s?(\d+(?:[.,]\d+)?)"), r"\1 đô la"),
    (re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)\s?[xX](?!\w)"), r"\1 lần"),
    (re.compile(r"\bvs\.?(?=\s)", re.IGNORECASE), "so với"),
    (re.compile(r"\be\.g\.", re.IGNORECASE), "ví dụ"),
    (re.compile(r"\bi\.e\.", re.IGNORECASE), "tức là"),
    (re.compile(r"\bR&D\b"), "nghiên cứu và phát triển"),
    (re.compile(r"(?<=\w)\s*&\s*(?=\w)"), " và "),
]


def apply_pronunciation_rules(text: str) -> str:
    for pattern, repl in _PRONUNCIATION_RULES:
        text = pattern.sub(repl, text)
    return text


def prepare_tts_text(text: str) -> str:
    """Chuẩn bị văn bản cho mọi engine: bỏ nhãn phụ đề, sửa ký hiệu hay đọc sai, khử lặp do LLM."""
    return sanitize_repetitions(apply_pronunciation_rules(strip_caption_tags(text or "")))


# ── Hậu kỳ audio: highpass + tốc độ + loudnorm 2 pass → MP3 mono ──

# Quá ngưỡng này thì coi render là thất bại thay vì âm thầm bỏ đoạn.
MAX_FAILED_SEGMENT_RATE = 0.03

LOUDNORM_TARGET_I = -16.0
LOUDNORM_TARGET_TP = -1.5
LOUDNORM_TARGET_LRA = 11.0
DEFAULT_BITRATE_KBPS = 96


def podcast_bitrate_kbps() -> int:
    """Bitrate MP3 cho podcast (env PODCAST_BITRATE, mặc định 96 kbps mono).

    96k mono là thừa cho giọng nói, và giữ được tập 40 phút dưới giới hạn 45MB
    của Telegram mà không phải nén lại lần hai.
    """
    raw = (os.getenv("PODCAST_BITRATE") or "").strip().lower().rstrip("k")
    try:
        return max(32, int(raw)) if raw else DEFAULT_BITRATE_KBPS
    except ValueError:
        return DEFAULT_BITRATE_KBPS


def podcast_bitrate() -> str:
    return f"{podcast_bitrate_kbps()}k"


def _loudnorm_spec() -> str:
    return f"loudnorm=I={LOUDNORM_TARGET_I:g}:TP={LOUDNORM_TARGET_TP:g}:LRA={LOUDNORM_TARGET_LRA:g}"


def _parse_loudnorm_json(stderr: str) -> dict | None:
    """Lấy khối JSON cuối cùng mà filter loudnorm in ra stderr."""
    import json

    start = stderr.rfind("{")
    end = stderr.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(stderr[start:end + 1])
    except ValueError:
        return None


def measure_loudness(path: Path, pre_filters: list[str] | None = None) -> dict | None:
    """Đo loudness (pass 1 của loudnorm). Trả dict input_i/input_tp/... hoặc None."""
    chain = ",".join([*(pre_filters or []), f"{_loudnorm_spec()}:print_format=json"])
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", chain, "-f", "null", "-"],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        return None
    return _parse_loudnorm_json(proc.stderr)


def _finite(value) -> bool:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return False
    return v == v and v not in (float("inf"), float("-inf"))


def encode_final_mp3(
    src: Path,
    dest: Path,
    speed: float = 1.0,
    bitrate: str | None = None,
    loudnorm: bool = True,
) -> bool:
    """Encode bản cuối của một tập podcast.

    Chuỗi xử lý: highpass 60Hz (bỏ DC/ù) → atempo → loudnorm 2 pass về
    -16 LUFS / -1.5 dBTP → MP3 mono 48kHz. Trả False nếu ffmpeg lỗi — không có
    đường lui ghi WAV, để caller biết là render thất bại.
    """
    pre = ["highpass=f=60"]
    tempo = _atempo_filter(speed)
    if tempo:
        pre.append(tempo)

    filters = list(pre)
    if loudnorm:
        m = measure_loudness(src, pre)
        keys = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
        if m and all(_finite(m.get(k)) for k in keys):
            filters.append(
                f"{_loudnorm_spec()}:measured_I={m['input_i']}:measured_TP={m['input_tp']}"
                f":measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}"
                f":offset={m['target_offset']}:linear=true"
            )
        elif m is not None:
            # Đo được nhưng ra -inf (gần như im lặng) → bỏ loudnorm, tránh khuếch đại nhiễu
            print("⚠️ [audio] Không đo được loudness hợp lệ, bỏ qua loudnorm.", file=sys.stderr)
        else:
            filters.append(_loudnorm_spec())

    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-i", str(src),
        "-af", ",".join(filters),
        "-ac", "1", "-ar", "48000",
        "-c:a", "libmp3lame", "-b:a", bitrate or podcast_bitrate(),
        str(dest),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        print(f"❌ Lỗi ffmpeg khi encode bản cuối: {proc.stderr[-800:]}", file=sys.stderr)
        return False
    return True


def _probe_duration(path: Path) -> float | None:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return None


def audio_qa(
    path: Path,
    script_text: str | None = None,
    engine: str | None = None,
    speed: float = 1.15,
) -> dict:
    """Kiểm tra nhanh một file podcast sau khi render.

    Trả dict gồm duration, lufs, true_peak, long_silences (khoảng lặng ≥3s),
    expected (thời lượng ước tính từ số ký tự), ok (False nếu lệch nặng) và
    problems (danh sách lý do). Không raise: QA không được làm hỏng job.
    """
    report: dict = {"ok": True, "problems": []}
    duration = _probe_duration(path)
    report["duration"] = duration
    if not duration:
        report["ok"] = False
        report["problems"].append("không đọc được thời lượng")
        return report

    m = measure_loudness(path)
    if m and _finite(m.get("input_i")):
        report["lufs"] = float(m["input_i"])
        report["true_peak"] = float(m["input_tp"]) if _finite(m.get("input_tp")) else None

    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
         "-af", "silencedetect=n=-45dB:d=3", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    report["long_silences"] = proc.stderr.count("silence_end")

    if script_text:
        expected = estimate_duration_sec(script_text, engine, speed)
        report["expected"] = expected
        ratio = duration / expected if expected else 1.0
        report["duration_ratio"] = ratio
        # Ngắn hơn nhiều → mất nội dung; dài hơn nhiều → TTS lặp/ảo giác.
        if ratio < 0.6 or ratio > 1.6:
            report["ok"] = False
            report["problems"].append(
                f"thời lượng {duration / 60:.1f}p lệch so với ước tính {expected / 60:.1f}p"
            )
    if report["long_silences"] > max(3, int(duration // 600)):
        report["problems"].append(f"{report['long_silences']} khoảng lặng ≥3s")
    return report


def write_mp3_chapters(
    mp3_path: Path,
    chapters: list[tuple[float, str]],
    title: str | None = None,
    artist: str | None = None,
    album: str | None = None,
) -> bool:
    """Ghi ID3 CHAP (chapter) + title/artist/album vào MP3 bằng ffmpeg, không encode lại.

    chapters: [(giây bắt đầu, tiêu đề)] tăng dần. Apple Podcasts / Overcast đọc
    được CHAP để hiện danh sách chương và cho nhảy chương.
    """
    duration = _probe_duration(mp3_path)
    if not duration:
        return False
    points = sorted((max(0.0, float(t)), name) for t, name in chapters if name)
    points = [p for p in points if p[0] < duration]

    def esc(v: str) -> str:
        return re.sub(r"([=;#\\\n])", r"\\\1", v)

    lines = [";FFMETADATA1"]
    for key, val in (("title", title), ("artist", artist), ("album", album)):
        if val:
            lines.append(f"{key}={esc(val)}")
    for i, (start, name) in enumerate(points):
        end = points[i + 1][0] if i + 1 < len(points) else duration
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(start * 1000)}",
                  f"END={int(end * 1000)}", f"title={esc(name)}"]

    meta = mp3_path.with_suffix(".ffmeta.txt")
    tmp = mp3_path.with_suffix(".chap_tmp.mp3")
    meta.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        proc = subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-i", str(mp3_path), "-i", str(meta),
             "-map", "0", "-map_metadata", "1", "-map_chapters", "1",
             "-c", "copy", "-id3v2_version", "3", str(tmp)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0 or not tmp.exists():
            print(f"⚠️ Không ghi được chapter: {proc.stderr[-400:]}", file=sys.stderr)
            tmp.unlink(missing_ok=True)
            return False
        tmp.replace(mp3_path)
        return True
    finally:
        meta.unlink(missing_ok=True)


def format_audio_qa(report: dict) -> str:
    """Dòng tóm tắt QA ngắn để gắn vào log / caption Telegram."""
    parts = []
    dur = report.get("duration")
    if dur:
        parts.append(f"⏱ {int(dur // 60)}:{int(dur % 60):02d}")
    if report.get("lufs") is not None:
        parts.append(f"{report['lufs']:.0f} LUFS")
    if report.get("problems"):
        parts.append("⚠️ " + "; ".join(report["problems"]))
    return " · ".join(parts)


def get_vieneu_model():
    """Lấy singleton instance của VieNeu-TTS v3 Turbo.

    Bắt buộc cho render đa giọng: khởi tạo model rất tốn thời gian, một tập 60
    lượt nói mà tạo model mỗi lượt thì trả giá init 60 lần.
    Lưu ý `vieneu.Vieneu` là factory function, không phải class.
    """
    global _vieneu_model
    if _vieneu_model is None:
        from vieneu import Vieneu
        print("🧠 [VieNeu-TTS v3 Turbo] Đang khởi tạo mô hình on-device (48kHz)...")
        _vieneu_model = Vieneu()
        print("✅ [VieNeu] Khởi tạo mô hình thành công!")
    return _vieneu_model


def get_zerotts_model():
    """Lấy singleton instance của mô hình ZeroTTS."""
    global _zerotts_model
    if _zerotts_model is None:
        from zerotts import ZeroTTS
        print("🧠 [ZeroTTS] Đang tải mô hình zeroweight-ai/ZeroTTS...")
        _zerotts_model = ZeroTTS.from_pretrained("zeroweight-ai/ZeroTTS")
        print("✅ [ZeroTTS] Khởi tạo mô hình thành công!")
    return _zerotts_model


def call_zerotts_tts(
    text: str,
    output_path: Path,
    voice: str = "maichi",
    speed: float = 1.0,
    cfg_scale: float = 1.0,
    audio_temperature: float = 0.8,
) -> bool:
    """Tổng hợp âm thanh bằng ZeroTTS (CPU Real-Time, 48kHz, WER 1.03%) và xuất MP3."""
    text = prepare_tts_text(text)
    try:
        from zerotts import normalize_vi_text
        from zerotts.audio import concat_with_silence, save_wav
        from zerotts.chunking import chunk_text, clean_segment_punctuation, normalize_punctuation
    except ImportError:
        print("❌ Chưa cài đặt zerotts. Vui lòng chạy: pip install zerotts", file=sys.stderr)
        return False

    target_voice = resolve_voice_code(voice, engine="zerotts")
    reader_name = get_reader_name(target_voice, engine="zerotts")

    print(f"🎙️ [ZeroTTS 48kHz] Khởi chạy tổng hợp ({len(text)} ký tự) với Host [{reader_name}] (Mã: {target_voice})...")
    start_t = time.perf_counter()

    try:
        tts = get_zerotts_model()
    except Exception as e:
        print(f"❌ Lỗi khởi tạo ZeroTTS model: {e}", file=sys.stderr)
        return False

    # 1. Chuẩn hóa tiếng Việt (ngày tháng, số tiền, giờ giấc, viết tắt)
    try:
        norm_text = normalize_vi_text(text)
    except Exception as e:
        print(f"⚠️ Cảnh báo chuẩn hóa văn bản ZeroTTS: {e}, dùng văn bản gốc...", file=sys.stderr)
        norm_text = text

    # 2. Phân đoạn câu (chunking) thông minh
    try:
        segments = [
            clean_segment_punctuation(s)
            for s in chunk_text(normalize_punctuation(norm_text), max_chunk_sec=15.0)
        ]
        segments = [s for s in segments if s.strip()]
    except Exception:
        segments = [norm_text]

    if not segments:
        segments = [norm_text]

    # 3. Tiến hành tổng hợp từng phân đoạn
    chunks = []
    sampling_kwargs = {
        "cfg_scale": cfg_scale,
        "audio_temperature": audio_temperature,
        "audio_topk": 25,
        "audio_topp": 0.95,
        "audio_repetition_penalty": 1.2,
    }

    try:
        for i, seg in enumerate(segments, 1):
            if len(segments) > 1:
                display_seg = seg[:65] + "…" if len(seg) > 65 else seg
                print(f"   [{i}/{len(segments)}] {display_seg}")
            audio_chunk = tts.synthesize(seg, voice=target_voice, **sampling_kwargs)
            chunks.append(audio_chunk)

        # 4. Ghép các mẩu âm thanh kèm khoảng lặng tự nhiên 0.15s
        audio = concat_with_silence(chunks, silence_sec=0.15, sample_rate=tts.sample_rate)
    except Exception as e:
        print(f"❌ Lỗi trong quá trình tổng hợp ZeroTTS: {e}", file=sys.stderr)
        return False

    elapsed = time.perf_counter() - start_t
    audio_dur = audio.shape[-1] / tts.sample_rate
    rtf = elapsed / audio_dur if audio_dur > 0 else 0
    print(f"⚡ [ZeroTTS] Hoàn tất {audio_dur:.1f}s âm thanh trong {elapsed:.2f}s (RTF: {rtf:.3f}x)")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp_wav:
        tmp_wav_path = Path(tmp_wav.name)

    try:
        save_wav(audio, str(tmp_wav_path), sample_rate=tts.sample_rate)

        # 5. Hậu kỳ: highpass + atempo + loudnorm → MP3 mono 48kHz
        if not encode_final_mp3(tmp_wav_path, output_path, speed=speed):
            return False

        print(f"🎉 Đã tạo thành công file Podcast MP3 (ZeroTTS 48kHz, {speed}x): {output_path}")
        return True
    finally:
        tmp_wav_path.unlink(missing_ok=True)


def call_vieneu_tts(
    text: str,
    output_path: Path,
    voice: str = "Minh Quân",
    ref_audio: str | Path | None = None,
    speed: float = 1.0,
) -> bool:
    """Tổng hợp giọng nói bằng VieNeu-TTS v3 Turbo on-device (48kHz) và xuất file MP3 studio."""
    text = prepare_tts_text(text)
    try:
        vieneu_model = get_vieneu_model()
    except ImportError:
        print("❌ Chưa cài đặt thư viện vieneu. Vui lòng chạy: pip install vieneu", file=sys.stderr)
        return False
    except Exception as e:
        print(f"❌ Lỗi khởi tạo VieNeu model: {e}", file=sys.stderr)
        return False

    target_voice = resolve_voice_code(voice, engine="vieneu")
    reader_name = get_reader_name(target_voice, engine="vieneu")
    print(f"🔊 [VieNeu] Đang tổng hợp giọng nói ({len(text)} ký tự) với Host [{reader_name}] ({target_voice})...")
    start_t = time.time()

    try:
        if ref_audio and Path(ref_audio).exists():
            print(f"🧬 [VieNeu] Đang thực hiện Voice Cloning tức thì từ audio mẫu: {ref_audio}")
            audio = vieneu_model.infer(text, ref_audio=str(ref_audio), denoise=True)
        else:
            audio = vieneu_model.infer(text, voice=target_voice)
    except Exception as e:
        print(f"❌ Lỗi khi thực hiện infer trên VieNeu: {e}", file=sys.stderr)
        return False

    elapsed = time.time() - start_t
    audio_dur = len(audio) / 48000
    rtf = elapsed / audio_dur if audio_dur > 0 else 0
    print(f"⚡ [VieNeu] Xử lý xong {audio_dur:.1f}s audio trong {elapsed:.2f}s (RTF: {rtf:.3f})")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp_wav:
        tmp_wav_path = Path(tmp_wav.name)

    try:
        vieneu_model.save(audio, str(tmp_wav_path))

        if not encode_final_mp3(tmp_wav_path, output_path, speed=speed):
            return False

        print(f"🎉 Đã tạo thành công file Podcast MP3 (VieNeu 48kHz, {speed}x): {output_path}")
        return True
    finally:
        tmp_wav_path.unlink(missing_ok=True)


def vbee_callback_url() -> str | None:
    """URL callback Vbee của chính mình (VBEE_CALLBACK_URL, hoặc server podcast)."""
    explicit = (os.getenv("VBEE_CALLBACK_URL") or "").strip()
    if explicit:
        return explicit
    base = (os.getenv("PODCAST_SERVER_BASE_URL") or "").strip().rstrip("/")
    return f"{base}/vbee-callback" if base else None


def call_vbee_tts(
    text: str,
    output_path: Path,
    app_id: str,
    token: str,
    voice_code: str = "hn_female_maiphuong_vdts_48k-fhg",
    speed: float = 1.15,
    finalize: bool = True,
) -> bool:
    """Gọi Vbee TTS API để sinh file âm thanh MP3 (Cloud dự phòng).

    finalize=True: file tải về được đưa qua hậu kỳ chung (loudnorm, mono).
    Render đa giọng truyền False vì sẽ hậu kỳ một lần sau khi ghép.
    """
    text = prepare_tts_text(text)
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    }

    payload = {
        "app_id": app_id,
        "response_type": "indirect",
        "input_text": text,
        "voice_code": voice_code,
        "audio_type": "mp3",
        "bitrate": 128,
        "speed_rate": speed,
    }
    # Ta tự poll trạng thái nên không cần callback. Trước đây callback trỏ tới
    # httpbin.org — gửi metadata mỗi request ra bên thứ ba. Chỉ đặt khi có URL
    # của chính mình.
    callback_url = vbee_callback_url()
    if callback_url:
        payload["callback_url"] = callback_url

    print(f"🎙️ Đang gửi kịch bản ({len(text)} ký tự) tới Vbee API với giọng [{voice_code}]...")
    try:
        res = requests.post(VBEE_TTS_URL, headers=headers, json=payload, timeout=30)
        data = res.json()
    except Exception as e:
        print(f"❌ Lỗi kết nối tới Vbee API: {e}", file=sys.stderr)
        return False

    if data.get("status") != 1 or "result" not in data or "request_id" not in data["result"]:
        print(f"❌ Vbee API trả về lỗi: {data}", file=sys.stderr)
        return False

    request_id = data["result"]["request_id"]
    print(f"⏳ Đang render audio trên Vbee (Request ID: {request_id})...")

    status_url = f"{VBEE_TTS_URL}/{request_id}"
    start_time = time.time()

    while time.time() - start_time < 360:
        time.sleep(6)
        try:
            status_res = requests.get(status_url, headers=headers, timeout=15)
            status_data = status_res.json()
        except Exception:
            continue

        res_info = status_data.get("result", {})
        status = res_info.get("status")
        progress = res_info.get("progress", 0)

        if status == "SUCCESS":
            audio_url = res_info.get("audio_link")
            print(f"✅ Render Vbee thành công! Đang tải file MP3...")
            output_path.parent.mkdir(parents=True, exist_ok=True)
            download_path = output_path.with_suffix(".vbee.mp3") if finalize else output_path
            with requests.get(audio_url, stream=True, timeout=60) as stream_res:
                stream_res.raise_for_status()
                with open(download_path, "wb") as f:
                    for chunk in stream_res.iter_content(chunk_size=16384):
                        f.write(chunk)
            if finalize:
                try:
                    # Vbee đã áp speed_rate phía server → không atempo lần nữa
                    if not encode_final_mp3(download_path, output_path, speed=1.0):
                        return False
                finally:
                    download_path.unlink(missing_ok=True)
            print(f"🎉 Đã lưu file Podcast MP3: {output_path}")
            return True
        elif status == "FAILED":
            print(f"❌ Render thất bại từ Vbee: {status_data}", file=sys.stderr)
            return False
        else:
            print(f"   ⏳ Đang xử lý âm thanh ({progress}%)...")

    print("❌ Hết thời gian chờ kết quả từ Vbee.", file=sys.stderr)
    return False


def call_tts(
    text: str,
    output_path: Path,
    voice: str | None = None,
    engine: str | None = None,
    speed: float = 1.15,
    ref_audio: str | Path | None = None,
    fallback: bool = True,
) -> bool:
    """Hàm thống nhất gọi TTS với cơ chế tự động fallback thông minh giữa các engine.
    
    Thứ tự ưu tiên fallback:
    - Nếu engine='zerotts': ZeroTTS -> VieNeu -> Vbee (nếu có key)
    - Nếu engine='vieneu': VieNeu -> ZeroTTS -> Vbee (nếu có key)
    - Nếu engine='vbee': Vbee -> ZeroTTS -> VieNeu
    """
    text = prepare_tts_text(text)
    env = load_env(ENV_PATH)
    active_engine = (engine or os.environ.get("TTS_ENGINE") or env.get("TTS_ENGINE") or "zerotts").lower().strip()

    def try_zerotts() -> bool:
        target_v = resolve_voice_code(voice, engine="zerotts")
        return call_zerotts_tts(text=text, output_path=output_path, voice=target_v, speed=speed)

    def try_vieneu() -> bool:
        target_v = resolve_voice_code(voice, engine="vieneu")
        clone_ref = ref_audio or os.environ.get("VIENEU_REF_AUDIO") or env.get("VIENEU_REF_AUDIO")
        return call_vieneu_tts(text=text, output_path=output_path, voice=target_v, ref_audio=clone_ref, speed=speed)

    def try_vbee() -> bool:
        app_id = os.environ.get("VBEE_APP_ID") or env.get("VBEE_APP_ID")
        token = os.environ.get("VBEE_TOKEN") or env.get("VBEE_TOKEN")
        if not app_id or not token:
            return False
        target_v = resolve_voice_code(voice, engine="vbee")
        return call_vbee_tts(text=text, output_path=output_path, app_id=app_id, token=token, voice_code=target_v, speed=speed)

    # Lập danh sách engine cần thử theo thứ tự ưu tiên
    if active_engine == "zerotts":
        engines_order = [("zerotts", try_zerotts), ("vieneu", try_vieneu), ("vbee", try_vbee)]
    elif active_engine == "vieneu":
        engines_order = [("vieneu", try_vieneu), ("zerotts", try_zerotts), ("vbee", try_vbee)]
    elif active_engine == "vbee":
        engines_order = [("vbee", try_vbee), ("zerotts", try_zerotts), ("vieneu", try_vieneu)]
    else:
        engines_order = [("zerotts", try_zerotts), ("vieneu", try_vieneu)]

    if not fallback:
        # Chỉ gọi duy nhất engine được chỉ định
        engines_order = [engines_order[0]]

    for eng_name, eng_func in engines_order:
        try:
            success = eng_func()
            if success and output_path.exists() and output_path.stat().st_size > 1024:
                return True
        except Exception as e:
            print(f"⚠️ Engine [{eng_name}] gặp lỗi: {e}", file=sys.stderr)

        if fallback and eng_name != engines_order[-1][0]:
            print(f"🔄 Đang chuyển tiếp fallback sang engine tiếp theo...", file=sys.stderr)

    return False


# ── 8. Render đa giọng (multi-voice) ──

class HostVoiceUnavailableError(ValueError):
    """Giọng HOST đã cấu hình không tồn tại trên engine đích."""


def _supported_voice_code(voice: str, engine: str) -> str | None:
    """Resolve chính xác một giọng, không rơi về giọng mặc định."""
    eng = (engine or "").lower().strip()
    catalog = {
        "zerotts": ZEROTTS_POPULAR_VOICES,
        "vieneu": VIENEU_POPULAR_VOICES,
        "vbee": VBEE_POPULAR_VOICES,
    }.get(eng, {})
    raw = str(voice).strip()
    if raw in catalog:
        return raw

    norm = raw.lower().replace(" ", "").replace("_", "").replace("-", "")
    for alias, code in VOICE_ALIASES.items():
        alias_norm = alias.replace(" ", "").replace("_", "").replace("-", "")
        if norm == alias_norm and code in catalog:
            return code
    return None


def _resolve_cast(voice_map: dict[str, str], engine: str) -> dict[str, str]:
    """Chuyển voice_map sang không gian mã giọng của engine đang hoạt động.

    Giữ nguyên mọi gán hợp lệ, kể cả khi một vai cố ý dùng chung
    giọng với HOST. Khi fallback sang engine khác, chỉ phân lại những
    giọng không được hỗ trợ. HOST luôn được ghim trước; nếu giọng
    HOST không có trên engine đích thì engine đó phải thất bại thay vì
    âm thầm thay bằng giọng mặc định.
    """
    eng = (engine or "").lower().strip()
    supported = {
        sid: resolved
        for sid, code in voice_map.items()
        if (resolved := _supported_voice_code(code, eng)) is not None
    }

    host_sid = next((sid for sid in voice_map if str(sid).upper() == "HOST"), None)
    if host_sid is not None and host_sid not in supported:
        raise HostVoiceUnavailableError(
            f"Giọng HOST '{voice_map[host_sid]}' không khả dụng trên engine '{eng}'; "
            "không tự động thay thế HOST."
        )

    if len(supported) == len(voice_map):
        return supported

    unsupported = [sid for sid in voice_map if sid not in supported]
    print(
        f"🔄 [multivoice] Engine '{eng}' không hỗ trợ giọng của "
        f"{', '.join(map(str, unsupported))}; chỉ phân lại các vai này...",
        file=sys.stderr,
    )
    roster = [(sid, voice_gender(code) or "male") for sid, code in voice_map.items()]
    converted = pick_voices_for_cast(
        roster,
        engine=eng,
        host_voice=supported.get(host_sid) if host_sid is not None else None,
        overrides=supported,
    )
    # Khôi phục thứ tự input để log và output luôn tất định.
    return {sid: converted[sid] for sid in voice_map}


def _turn_gap(silence_turn, prev_turn: tuple[str, str], turn: tuple[str, str]) -> float:
    """Khoảng lặng khi đổi người nói: số cố định, hoặc hàm (lượt trước, lượt này) → giây."""
    return float(silence_turn(prev_turn, turn)) if callable(silence_turn) else float(silence_turn)


def _render_multivoice_numpy(
    turns: list[tuple[str, str]],
    output_path: Path,
    voice_map: dict[str, str],
    engine: str,
    speed: float,
    silence_sentence: float,
    silence_turn: float | Callable[[tuple[str, str], tuple[str, str]], float],
    bitrate: str,
    progress: Callable[[int, int, str], None] | None = None,
    turn_starts: list[tuple[str, float]] | None = None,
) -> bool:
    """Render đa giọng cho các engine on-device trả về numpy array (vieneu, zerotts).

    turn_starts: nếu truyền list, được điền (mã người nói, giây bắt đầu) của từng
    lượt trong file cuối (đã tính tốc độ) — dùng để ghi chapter marker.
    """
    import numpy as np

    if engine == "zerotts":
        model = get_zerotts_model()
        sample_rate = model.sample_rate
        sampling_kwargs = {
            "cfg_scale": 1.0,
            "audio_temperature": 0.8,
            "audio_topk": 25,
            "audio_topp": 0.95,
            "audio_repetition_penalty": 1.2,
        }

        def synth(seg: str, voice: str):
            return model.synthesize(seg, voice=voice, **sampling_kwargs)

        from zerotts.audio import save_wav as _save_wav

        def write_wav(audio, path: Path) -> None:
            _save_wav(audio, str(path), sample_rate=sample_rate)
    else:
        model = get_vieneu_model()
        sample_rate = 48000

        def synth(seg: str, voice: str):
            return model.infer(seg, voice=voice)

        def write_wav(audio, path: Path) -> None:
            model.save(audio, str(path))

    gap_sentence = np.zeros(int(silence_sentence * sample_rate), dtype=np.float32)
    fade_len = max(1, int(0.005 * sample_rate))
    fade_in = np.linspace(0.0, 1.0, fade_len, dtype=np.float32)
    fade_out = fade_in[::-1]

    def _smooth(audio):
        """Bỏ DC offset và fade 5ms hai đầu để mối nối không bị 'click'."""
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            return audio
        audio = audio - float(np.mean(audio))
        n = min(fade_len, audio.size // 2)
        if n > 0:
            audio[:n] *= fade_in[:n] if n == fade_len else np.linspace(0.0, 1.0, n, dtype=np.float32)
            audio[-n:] *= fade_out[-n:] if n == fade_len else np.linspace(1.0, 0.0, n, dtype=np.float32)
        return audio

    default_voice = resolve_voice_code(None, engine=engine)
    # (audio, speaker_id | None) — None là khoảng lặng, không tham gia cân mức giọng
    pieces: list[tuple] = []
    prev_speaker: str | None = None
    total = len(turns)
    failed = 0
    attempted = 0

    cursor = 0  # số mẫu đã ghép, để biết mỗi lượt bắt đầu ở giây thứ mấy
    if turn_starts is not None:
        turn_starts.clear()

    for idx, (speaker_id, text) in enumerate(turns):
        # Khoảng lặng đặt GIỮA các mảnh (không có khoảng lặng thừa ở đuôi file),
        # và chỉ dùng khoảng lặng dài khi thực sự đổi người nói.
        if prev_speaker is not None:
            if speaker_id != prev_speaker:
                gap = np.zeros(int(_turn_gap(silence_turn, turns[idx - 1], turns[idx]) * sample_rate), dtype=np.float32)
            else:
                gap = gap_sentence
            pieces.append((gap, None))
            cursor += gap.size
        if turn_starts is not None:
            turn_starts.append((speaker_id, cursor / sample_rate / max(speed, 0.01)))

        voice = voice_map.get(speaker_id) or default_voice
        segments = _segment_for_engine(text, engine)
        if progress:
            progress(idx + 1, total, speaker_id)
        else:
            reader = get_reader_name(voice, engine)
            print(f"   [{idx + 1}/{total}] 🔊 {speaker_id} · {reader} ({len(text)} ký tự, {len(segments)} đoạn)")

        for seg_idx, seg in enumerate(segments):
            if seg_idx:
                pieces.append((gap_sentence, None))
                cursor += gap_sentence.size
            attempted += 1
            try:
                audio = _smooth(synth(seg, voice))
                pieces.append((audio, speaker_id))
                cursor += audio.size
            except Exception as e:
                failed += 1
                print(f"   ⚠️ Đoạn lỗi (lượt {idx + 1}, đoạn {seg_idx + 1}): {e}", file=sys.stderr)

        prev_speaker = speaker_id

    if not any(spk is not None for _, spk in pieces):
        print("❌ [multivoice] Không tổng hợp được đoạn âm thanh nào.", file=sys.stderr)
        return False
    if failed:
        rate = failed / max(attempted, 1)
        print(f"⚠️ [multivoice] {failed}/{attempted} đoạn lỗi tổng hợp ({rate:.1%}).", file=sys.stderr)
        if rate > MAX_FAILED_SEGMENT_RATE:
            # Bỏ qua quá nhiều đoạn = tập podcast bị thủng nội dung mà vẫn báo thành công.
            print("❌ [multivoice] Tỉ lệ lỗi vượt ngưỡng, huỷ render.", file=sys.stderr)
            return False

    # Cân mức giữa các giọng: mỗi người nói được đưa về cùng RMS trung vị, để
    # các lượt thoại không lúc to lúc nhỏ. loudnorm sau đó lo mức tổng thể.
    speaker_rms: dict[str, float] = {}
    for spk in {spk for _, spk in pieces if spk is not None}:
        voiced = [a for a, s in pieces if s == spk and a.size]
        if voiced:
            cat = np.concatenate(voiced)
            speaker_rms[spk] = float(np.sqrt(np.mean(cat * cat))) if cat.size else 0.0
    positive = sorted(v for v in speaker_rms.values() if v > 1e-6)
    if len(positive) > 1:
        target = positive[len(positive) // 2]
        gains = {
            spk: min(2.0, max(0.5, target / rms)) if rms > 1e-6 else 1.0
            for spk, rms in speaker_rms.items()
        }
        pieces = [(a * gains[s] if s is not None else a, s) for a, s in pieces]

    master = np.concatenate([a for a, _ in pieces])

    # Chống clipping trước khi ghi WAV (loudnorm sẽ đặt lại mức cuối).
    peak = float(np.max(np.abs(master))) if master.size else 0.0
    if peak > 0.99:
        master = (master / peak) * 0.99

    duration_sec = len(master) / sample_rate
    print(f"⏱️ [multivoice] Tổng thời lượng thô: {duration_sec / 60:.2f} phút ({duration_sec:.1f}s)")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp_wav:
        tmp_wav_path = Path(tmp_wav.name)

    try:
        write_wav(master, tmp_wav_path)
        if not encode_final_mp3(tmp_wav_path, output_path, speed=speed, bitrate=bitrate):
            return False

        size_mb = output_path.stat().st_size / (1024 * 1024)
        print(f"🎉 Đã tạo file Podcast đa giọng ({engine} 48kHz, {speed}x, {bitrate}): {output_path} ({size_mb:.2f} MB)")
        return True
    finally:
        tmp_wav_path.unlink(missing_ok=True)


def _render_multivoice_vbee(
    turns: list[tuple[str, str]],
    output_path: Path,
    voice_map: dict[str, str],
    speed: float,
    silence_sentence: float,
    silence_turn: float | Callable[[tuple[str, str], tuple[str, str]], float],
    bitrate: str,
    app_id: str,
    token: str,
    progress: Callable[[int, int, str], None] | None = None,
) -> bool:
    """Render đa giọng qua Vbee Cloud: mỗi lượt một file MP3 rồi ghép bằng ffmpeg."""
    default_voice = resolve_voice_code(None, engine="vbee")
    total = len(turns)

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        rendered: list[tuple[Path, float]] = []   # (file, khoảng lặng nối sau file này)

        for idx, (speaker_id, text) in enumerate(turns):
            voice = voice_map.get(speaker_id) or default_voice
            part_path = tmp / f"turn_{idx:04d}.mp3"
            if progress:
                progress(idx + 1, total, speaker_id)
            else:
                print(f"   [{idx + 1}/{total}] ☁️ {speaker_id} · {get_reader_name(voice, 'vbee')} ({len(text)} ký tự)")

            # speed=1.0 là cố ý: Vbee áp speed_rate phía server còn nhánh numpy áp
            # atempo trong ffmpeg. Áp tốc độ ĐÚNG MỘT LẦN lúc ghép để hai nhánh
            # dùng chung một định nghĩa `speed` (nếu không sẽ nhân đôi và phá bộ
            # ước lượng thời lượng của split_into_episodes).
            try:
                ok = call_vbee_tts(
                    text=text, output_path=part_path, app_id=app_id, token=token,
                    voice_code=voice, speed=1.0, finalize=False,
                )
            except Exception as e:
                print(f"   ⚠️ Lượt {idx + 1} lỗi: {e}", file=sys.stderr)
                ok = False

            if ok and part_path.exists() and part_path.stat().st_size > 1024:
                next_speaker = turns[idx + 1][0] if idx + 1 < total else None
                if next_speaker is None:
                    gap = 0.0          # không để im lặng thừa ở đuôi file
                elif next_speaker != speaker_id:
                    gap = _turn_gap(silence_turn, turns[idx], turns[idx + 1])
                else:
                    gap = silence_sentence
                rendered.append((part_path, gap))

        if not rendered:
            print("❌ [multivoice/vbee] Không render được lượt nào.", file=sys.stderr)
            return False
        failed = total - len(rendered)
        if failed and failed / total > MAX_FAILED_SEGMENT_RATE:
            print(f"❌ [multivoice/vbee] {failed}/{total} lượt lỗi, vượt ngưỡng — huỷ render.", file=sys.stderr)
            return False

        return _concat_mp3_with_gaps(rendered, output_path, speed, bitrate, tmp)


def _concat_mp3_with_gaps(
    rendered: list[tuple[Path, float]],
    output_path: Path,
    speed: float,
    bitrate: str,
    workdir: Path,
    group_size: int = 40,
) -> bool:
    """Ghép các MP3 kèm khoảng lặng bằng concat FILTER (không dùng concat demuxer).

    Concat demuxer sai ở đây vì: `-c copy` để lại khoảng trống encoder-delay và
    tiếng click ở mỗi mối nối; nó đòi tham số stream giống hệt nhau, trong khi
    Vbee trả 128kbps không khớp file sinh tại chỗ. Filter `apad=pad_dur=` tự tổng
    hợp khoảng lặng inline nên không cần file silence rời và mỗi mối nối có thể
    có độ dài khác nhau.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)

    def run_group(items: list[tuple[Path, float]], dest: Path) -> bool:
        cmd = ["ffmpeg", "-y"]
        for path, _ in items:
            cmd.extend(["-i", str(path)])

        filters = []
        labels = []
        for i, (_, gap) in enumerate(items):
            label = f"a{i}"
            if gap > 0:
                filters.append(f"[{i}:a]apad=pad_dur={gap:g}[{label}]")
            else:
                filters.append(f"[{i}:a]anull[{label}]")
            labels.append(f"[{label}]")

        chain = "".join(labels) + f"concat=n={len(items)}:v=0:a=1[c]"
        filters.extend([chain, "[c]aresample=48000[out]"])

        cmd.extend(["-filter_complex", ";".join(filters), "-map", "[out]"])
        cmd.extend(["-c:a", "pcm_s16le", "-ar", "48000"])
        cmd.append(str(dest))

        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            print(f"❌ Lỗi ffmpeg khi ghép: {proc.stderr[-800:]}", file=sys.stderr)
            return False
        return True

    # Ghép ra WAV rồi hậu kỳ một lần (tempo + loudnorm) qua encode_final_mp3.
    master_wav = workdir / "master.wav"

    def finish() -> bool:
        return encode_final_mp3(master_wav, output_path, speed=speed, bitrate=bitrate)

    # Gom theo nhóm để filtergraph và dòng lệnh không vượt giới hạn OS/ffmpeg.
    if len(rendered) <= group_size:
        return run_group(rendered, master_wav) and finish()

    groups: list[tuple[Path, float]] = []
    for gi in range(0, len(rendered), group_size):
        batch = rendered[gi:gi + group_size]
        # Khoảng lặng nối giữa hai nhóm thuộc về phần tử cuối của nhóm trước
        trailing_gap = batch[-1][1]
        batch = batch[:-1] + [(batch[-1][0], 0.0)]
        inter = workdir / f"group_{gi // group_size:03d}.wav"
        if not run_group(batch, inter):
            return False
        groups.append((inter, trailing_gap))

    groups = groups[:-1] + [(groups[-1][0], 0.0)]
    return run_group(groups, master_wav) and finish()


def render_multivoice(
    turns: list[tuple[str, str]],
    output_path: Path,
    voice_map: dict[str, str],
    engine: str | None = None,
    speed: float = 1.15,
    silence_sentence: float = 0.20,
    silence_turn: float | Callable[[tuple[str, str], tuple[str, str]], float] = 0.65,
    bitrate: str | None = None,
    fallback: bool = True,
    progress: Callable[[int, int, str], None] | None = None,
    turn_starts: list[tuple[str, float]] | None = None,
) -> bool:
    """Render một kịch bản đa giọng [(speaker_id, text)] thành một file MP3 duy nhất.

    turn_starts: xem _render_multivoice_numpy. Engine Vbee không điền (để trống).

    Args:
        turns: Danh sách lượt nói (mã người nói, nội dung).
        voice_map: Ánh xạ mã người nói → mã giọng (xem pick_voices_for_cast).
        silence_sentence: Khoảng lặng giữa các câu trong cùng một lượt.
        silence_turn: Khoảng lặng khi đổi người nói — số giây, hoặc hàm
            (lượt trước, lượt này) → giây để đổi nhịp theo ngữ cảnh.
        progress: Callback (chỉ_số, tổng, mã_người_nói) để báo tiến độ.
    """
    bitrate = bitrate or podcast_bitrate()
    clean_turns = [
        (str(sid), prepare_tts_text(text).strip())
        for sid, text in (turns or [])
        if text and str(text).strip()
    ]
    clean_turns = [(sid, text) for sid, text in clean_turns if text]
    if not clean_turns:
        print("❌ [multivoice] Kịch bản rỗng.", file=sys.stderr)
        return False

    env = load_env(ENV_PATH)
    active_engine = (engine or os.environ.get("TTS_ENGINE") or env.get("TTS_ENGINE") or "zerotts").lower().strip()

    def try_engine(eng: str) -> bool:
        cast = _resolve_cast(voice_map, eng)
        print(f"🎭 [multivoice/{eng}] Dàn giọng: {describe_cast(cast, eng)}")
        if eng == "vbee":
            app_id = os.environ.get("VBEE_APP_ID") or env.get("VBEE_APP_ID")
            token = os.environ.get("VBEE_TOKEN") or env.get("VBEE_TOKEN")
            if not app_id or not token:
                return False
            if turn_starts is not None:
                turn_starts.clear()
            return _render_multivoice_vbee(
                clean_turns, output_path, cast, speed, silence_sentence,
                silence_turn, bitrate, app_id, token, progress,
            )
        return _render_multivoice_numpy(
            clean_turns, output_path, cast, eng, speed, silence_sentence,
            silence_turn, bitrate, progress, turn_starts,
        )

    if active_engine == "vieneu":
        order = ["vieneu", "zerotts", "vbee"]
    elif active_engine == "vbee":
        order = ["vbee", "zerotts", "vieneu"]
    else:
        order = ["zerotts", "vieneu", "vbee"]

    if not fallback:
        order = order[:1]

    for eng in order:
        try:
            if try_engine(eng) and output_path.exists() and output_path.stat().st_size > 1024:
                return True
        except Exception as e:
            print(f"⚠️ [multivoice] Engine [{eng}] gặp lỗi: {e}", file=sys.stderr)
        if fallback and eng != order[-1]:
            print("🔄 [multivoice] Chuyển tiếp fallback sang engine tiếp theo...", file=sys.stderr)

    return False


# ── 9. Ước lượng thời lượng & cắt tập ──

def estimate_duration_sec(text: str, engine: str | None = None, speed: float = 1.15) -> float:
    """Ước lượng thời lượng đọc (giây) từ số ký tự tiếng Việt."""
    eng = (engine or get_default_engine()).lower().strip()
    cps = VI_CHARS_PER_SEC_1X.get(eng, DEFAULT_VI_CHARS_PER_SEC_1X)
    return len(text or "") / (cps * max(speed, 0.01))


def estimate_turns_seconds(
    turns: list[tuple[str, str]],
    engine: str | None = None,
    speed: float = 1.15,
    silence_sentence: float = 0.20,
    silence_turn: float = 0.65,
) -> list[float]:
    """Thời lượng ước lượng của TỪNG lượt nói, đã gồm khoảng lặng dẫn vào lượt đó.

    Khoảng lặng được CHIA cho speed vì atempo áp lên toàn bộ waveform đã ghép nên
    nén cả phần im lặng. Làm ngược lại sai ~4% trên kịch bản nhiều đối thoại.
    """
    eng = (engine or get_default_engine()).lower().strip()
    cps = VI_CHARS_PER_SEC_1X.get(eng, DEFAULT_VI_CHARS_PER_SEC_1X)
    spd = max(speed, 0.01)

    out: list[float] = []
    prev_speaker: str | None = None
    for speaker_id, text in turns:
        n_sentences = max(1, len(split_text_into_sentences(text)))
        cost = len(text) / (cps * spd)
        cost += (n_sentences - 1) * silence_sentence / spd
        if prev_speaker is not None:
            cost += (silence_turn if speaker_id != prev_speaker else silence_sentence) / spd
        out.append(cost)
        prev_speaker = speaker_id
    return out


def split_into_episodes(
    turns: list[tuple[str, str]],
    target_minutes: float = 40.0,
    max_mb: float = 45.0,
    engine: str | None = None,
    speed: float = 1.15,
    bitrate_kbps: int | None = None,
    silence_sentence: float = 0.20,
    silence_turn: float = 0.65,
    prefer_speaker_break: bool = True,
) -> list[list[tuple[str, str]]]:
    """Cắt danh sách lượt nói dài thành N tập, luôn cắt tại ranh giới lượt nói.

    Trả về list chứa đúng một list khi không cần cắt, để người gọi không phải
    xử lý trường hợp đặc biệt.
    """
    if not turns:
        return []

    bitrate_kbps = bitrate_kbps or podcast_bitrate_kbps()
    bytes_per_sec = bitrate_kbps * 1000 / 8
    size_cap_sec = max(60.0, (max_mb * 1024 * 1024 - MP3_ID3_OVERHEAD_BYTES) / bytes_per_sec)
    target_cap_sec = target_minutes * 60.0
    cap_sec = min(target_cap_sec, size_cap_sec)

    binding = "dung lượng" if size_cap_sec < target_cap_sec else "thời lượng"
    print(
        f"✂️ [split] Trần mỗi tập: {cap_sec / 60:.1f} phút "
        f"(khống chế bởi {binding}; thời lượng={target_cap_sec / 60:.0f}p, "
        f"dung lượng={size_cap_sec / 60:.1f}p @ {bitrate_kbps}kbps / {max_mb:g}MB)"
    )
    if binding == "dung lượng":
        print(
            f"   💡 Muốn tập dài {target_minutes:g} phút thì hạ bitrate xuống "
            f"{int(max_mb * 1024 * 1024 * 8 / 1000 / target_cap_sec / 8) * 8}kbps hoặc thấp hơn (gợi ý: 128k)."
        )

    # Lượt đơn dài hơn cả một tập: cắt theo câu thành các sub-turn CÙNG người nói.
    expanded: list[tuple[str, str]] = []
    for speaker_id, text in turns:
        if estimate_duration_sec(text, engine, speed) <= cap_sec:
            expanded.append((speaker_id, text))
            continue
        sentences = split_text_into_sentences(text)
        print(
            f"⚠️ [split] Một lượt nói của '{speaker_id}' dài hơn trần một tập "
            f"({len(text)} ký tự); buộc phải cắt giữa lượt thành {len(sentences)} câu.",
            file=sys.stderr,
        )
        buf: list[str] = []
        for sent in sentences:
            candidate = " ".join(buf + [sent])
            if buf and estimate_duration_sec(candidate, engine, speed) > cap_sec * 0.9:
                expanded.append((speaker_id, " ".join(buf)))
                buf = [sent]
            else:
                buf.append(sent)
        if buf:
            expanded.append((speaker_id, " ".join(buf)))

    costs = estimate_turns_seconds(expanded, engine, speed, silence_sentence, silence_turn)

    episodes: list[list[tuple[str, str]]] = []
    current: list[tuple[str, str]] = []
    current_costs: list[float] = []
    running = 0.0
    lookback_sec = 0.12 * cap_sec

    for turn, cost in zip(expanded, costs):
        if current and running + cost > cap_sec:
            cut_at = len(current)
            if prefer_speaker_break:
                # Cắt giữa một cặp hỏi–đáp nghe như file hỏng: lùi lại tìm chỗ
                # đổi người nói gần nhất trong cửa sổ 12% độ dài tập.
                back = 0.0
                for k in range(len(current) - 1, 0, -1):
                    back += current_costs[k]
                    if back > lookback_sec:
                        break
                    if current[k][0] != current[k - 1][0]:
                        cut_at = k
                        break

            episodes.append(current[:cut_at])
            carried = current[cut_at:]
            carried_costs = current_costs[cut_at:]
            current, current_costs = carried, carried_costs
            running = sum(carried_costs)

        current.append(turn)
        current_costs.append(cost)
        running += cost

    if current:
        episodes.append(current)

    # Tập cuối quá ngắn thì gộp vào tập trước (nếu vẫn dưới giới hạn CỨNG).
    if len(episodes) > 1:
        last_cost = sum(estimate_turns_seconds(episodes[-1], engine, speed, silence_sentence, silence_turn))
        prev_cost = sum(estimate_turns_seconds(episodes[-2], engine, speed, silence_sentence, silence_turn))
        if last_cost < 0.25 * cap_sec and (last_cost + prev_cost) < size_cap_sec:
            print(f"🔗 [split] Gộp tập cuối ({last_cost / 60:.1f}p) vào tập trước để tránh tập quá ngắn.")
            episodes[-2].extend(episodes[-1])
            episodes.pop()

    for i, ep in enumerate(episodes, 1):
        dur = sum(estimate_turns_seconds(ep, engine, speed, silence_sentence, silence_turn))
        print(f"   📼 Tập {i}/{len(episodes)}: {len(ep)} lượt, ~{dur / 60:.1f} phút, ~{dur * bytes_per_sec / 1024 / 1024:.1f} MB")

    return episodes


def episode_output_paths(base_path: Path, n_parts: int) -> list[Path]:
    """1 tập -> [base]; N tập -> base_e1.mp3, base_e2.mp3, ..."""
    base_path = Path(base_path)
    if n_parts <= 1:
        return [base_path]
    return [
        base_path.with_name(f"{base_path.stem}_e{i}{base_path.suffix}")
        for i in range(1, n_parts + 1)
    ]


def ensure_under_telegram_limit(
    path: Path,
    max_bytes: int = TELEGRAM_MAX_UPLOAD_BYTES,
    ladder: tuple[str, ...] = ("80k", "64k", "48k"),
) -> Path:
    """Nếu file vượt hạn mức Telegram thì RE-ENCODE xuống bitrate thấp hơn.

    Không bao giờ render lại TTS: sai số ước lượng ±6% có thể đẩy một tập 45MB
    thành 48MB, và render lại thì vừa chậm vừa vô nghĩa.
    """
    path = Path(path)
    if not path.exists() or path.stat().st_size <= max_bytes:
        return path

    current_kbps = podcast_bitrate_kbps()
    for bitrate in ladder:
        # Chỉ nén XUỐNG: bậc cao hơn bitrate hiện tại chỉ làm file to ra.
        if int(bitrate.rstrip("k")) >= current_kbps:
            continue
        size_mb = path.stat().st_size / (1024 * 1024)
        print(
            f"📉 [telegram] {path.name} nặng {size_mb:.1f}MB > hạn mức "
            f"{max_bytes / 1024 / 1024:.0f}MB. Đang nén lại ở {bitrate}..."
        )
        tmp_out = path.with_name(f"{path.stem}.reenc{path.suffix}")
        proc = subprocess.run(
            ["ffmpeg", "-y", "-i", str(path), "-c:a", "libmp3lame",
             "-b:a", bitrate, "-ac", "1", "-ar", "48000", str(tmp_out)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0 or not tmp_out.exists():
            print(f"⚠️ Nén lại thất bại ở {bitrate}: {proc.stderr[-400:]}", file=sys.stderr)
            tmp_out.unlink(missing_ok=True)
            continue

        tmp_out.replace(path)
        if path.stat().st_size <= max_bytes:
            print(f"✅ [telegram] Đã nén còn {path.stat().st_size / 1024 / 1024:.1f}MB ({bitrate}).")
            return path

    print(
        f"⚠️ [telegram] {path.name} vẫn vượt hạn mức sau khi nén hết mức. "
        f"Cần cắt tập ngắn hơn.",
        file=sys.stderr,
    )
    return path


def print_available_voices():
    """Hiển thị danh sách giọng đọc theo từng engine."""
    curr_engine = get_default_engine()
    curr_voice = resolve_voice_code(engine=curr_engine)

    print("\n🎧 DANH SÁCH GIỌNG ĐỌC HỖ TRỢ (AUDIOBOOK & PODCAST):")
    print("=" * 85)

    print(f"⚡ 1. ZEROTTS (CPU Real-Time 48kHz, WER 1.03%, Đọc song ngữ Anh-Việt chuẩn):")
    if curr_engine == "zerotts":
        print(f"   [ĐANG LÀ ENGINE MẶC ĐỊNH]")
    print("-" * 85)
    for code, desc in ZEROTTS_POPULAR_VOICES.items():
        is_cur = " [ĐANG CHỌN]" if curr_engine == "zerotts" and code == curr_voice else ""
        print(f"• {code:15} -> {desc}{is_cur}")

    print(f"\n🦜 2. VIENEU-TTS v3 Turbo (On-device 48kHz, Hỗ trợ Voice Cloning tức thì):")
    if curr_engine == "vieneu":
        print(f"   [ĐANG LÀ ENGINE MẶC ĐỊNH]")
    print("-" * 85)
    for code, desc in VIENEU_POPULAR_VOICES.items():
        is_cur = " [ĐANG CHỌN]" if curr_engine == "vieneu" and code == curr_voice else ""
        print(f"• {code:25} -> {desc}{is_cur}")

    print(f"\n☁️ 3. VBEE AIVoice (Cloud API):")
    if curr_engine == "vbee":
        print(f"   [ĐANG LÀ ENGINE MẶC ĐỊNH]")
    print("-" * 85)
    for code, desc in VBEE_POPULAR_VOICES.items():
        is_cur = " [ĐANG CHỌN]" if curr_engine == "vbee" and code == curr_voice else ""
        print(f"• {code:35} -> {desc}{is_cur}")

    print("=" * 85)
    print(f"💡 Cấu hình mặc định trong file .env:")
    print(f"   TTS_ENGINE=\"zerotts\"   # hoặc \"vieneu\", \"vbee\"")
    print(f"   ZEROTTS_VOICE=\"maichi\"\n")
