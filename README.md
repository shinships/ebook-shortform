# ebook-shortform

Bộ công cụ CLI và pipeline tự động hóa xử lý ebook toàn diện bằng LLM: hỗ trợ dịch thuật toàn văn chuẩn xác, biên soạn **tóm tắt chuyên sâu kiểu Shortform** (microlearning), đóng gói chuẩn EPUB3, và tích hợp **Telegram Book Bot 2 chiều chạy ngầm 24/7** với menu tương tác 1-chạm.

Dự án gồm các thành phần cốt lõi:

- **`ebook-translate`** — Dịch toàn bộ ebook tiếng Anh sang tiếng Việt, bảo toàn định dạng HTML/CSS, cấu trúc chương mục và hệ thống thuật ngữ nhất quán.
- **`ebook-summarize`** — Biên soạn tóm tắt ebook thành "sách hướng dẫn chuyên sâu" kiểu Shortform: mỗi bài 15–25 phút trả lời *vì sao ý tưởng quan trọng → cơ chế hoạt động & case study → góc nhìn mở rộng/đối chiếu → tóm lược điểm cốt lõi → bài tập tự vấn & hành động thực tiễn*.
- **`auto-pipeline.sh`** — Dây chuyền tự động hóa: theo dõi thư mục `inbox/`, tự động tóm tắt sách, ghi log chi tiết và đẩy thẳng file `.epub` vào Topic Telegram.
- **`scripts/generate_podcast.py`** — Công cụ CLI sản xuất Audio Podcast/Audiobook: kịch bản đàm thoại solo lôi cuốn biên soạn bởi Gemini và render âm thanh độ phân giải cao 48kHz bằng **ZeroTTS** (mặc định CPU real-time), **VieNeu-TTS v3 Turbo** (on-device) hoặc Vbee Cloud API.
- **`scripts/telegram_inbound_bot.py`** — Dịch vụ Telegram Bot chuyên biệt 24/7 trên macOS (`@ebookshort_bot`), hỗ trợ gửi sách từ điện thoại, tương tác bằng nút bấm 1-chạm (Dịch toàn bộ, Tóm tắt Shortform, Đọc thử chương đầu), Instant 1-Page Brief và quản lý thư viện sách.
- **`scripts/setup_schedule.sh`** — Bộ công cụ quản trị daemon launchd cho hệ thống bot và lịch xử lý tự động hàng ngày.

---

### Điểm nổi bật

- **Đa định dạng đầu vào**: Hỗ trợ `.epub`, `.pdf` (bao gồm cả PDF văn bản và PDF trang scan — tự động OCR bằng LLM Vision không cần cài Tesseract).
- **Đầu ra chuẩn EPUB3**: Giữ nguyên hình ảnh, trang bìa tiêu chuẩn (EPUB2 + EPUB3), mục lục điều hướng phân cấp (nav + ncx) và font chữ tiếng Việt hiển thị đẹp mắt trên Apple Books, Kindle, Kobo.
- **Cấu trúc tóm tắt đa chiều**: Mỗi bài học đi qua chuỗi phân tích nhân quả (*reasoning*), bóc tách bối cảnh, giới hạn áp dụng & giả định ngầm (*assumptions & limits*), kèm box *Góc nhìn thêm* đối chiếu triết lý tác giả với các học giả/chuyên gia khác.
- **Tương tác 2 chiều qua Telegram 24/7**: Gửi sách trực tiếp qua Telegram trên điện thoại, tương tác menu nút bấm chọn Dịch hoặc Tóm tắt, nhận ngay bản tóm tắt 1 trang và file EPUB hoàn thiện, đồng bộ thẳng về nhóm và topic thảo luận.
- **Ảnh bìa thông minh**: Kiểm duyệt ảnh bìa bằng LLM Vision để tránh tình trạng lấy nhầm trang scan mục lục/chữ li ti làm bìa sách (lỗi phổ biến khi convert qua Calibre).
- **Cơ chế Cache thông minh**: Khi bị ngắt giữa chừng (Ctrl+C, mạng chập chờn), chỉ cần chạy lại là hệ thống tiếp tục từ điểm dừng, không tốn thêm chi phí LLM.

---

## Cài đặt

Yêu cầu Python 3.10 trở lên.

### Trên macOS / Linux

```bash
git clone https://github.com/shinships/ebook-shortform.git
cd ebook-shortform

# Tạo virtual environment và kích hoạt
python3 -m venv .venv
source .venv/bin/activate

# Cài đặt gói ở chế độ editable
pip install -e .

# Tạo file cấu hình môi trường
cp .env.example .env
```

### Trên Windows (PowerShell)

```powershell
git clone https://github.com/shinships/ebook-shortform.git
cd ebook-shortform

python -m venv .venv
.\.venv\Scripts\Activate.ps1

pip install -e .
Copy-Item .env.example .env
```

---

## Cấu hình Backend LLM, Telegram & TTS Audio

Bạn có thể cấu hình các biến môi trường trực tiếp trong file `.env` hoặc export ra terminal. Tool tự động nhận diện theo thứ tự ưu tiên:

### 1. Cấu hình file `.env` (Khuyến nghị)

Mở file `.env` (tạo từ `.env.example`) và điền các thông tin của bạn:

```bash
# LLM Backend API Keys (Gemini API key chính, Vertex AI backup)
GEMINI_API_KEY="your_gemini_api_key"
GOOGLE_CLOUD_PROJECT="your_gcp_project_id"

# AICoworker OpenAI-compatible proxy (tùy chọn; export trong environment của process)
# LLM_PROVIDER="aicoworker"
# LLM_MODEL="your-primary-proxy-model"
# AICOWORKER_LLM_BASE_URL="http://127.0.0.1:23334/v1"
# AICOWORKER_LLM_API_KEY="your_proxy_api_key"
# AICOWORKER_LLM_FALLBACK_MODELS="fallback-model-a,fallback-model-b"

# Telegram Bot (để gửi và nhận file qua Telegram 24/7)
TELEGRAM_BOT_TOKEN="your_bot_token_here"
TELEGRAM_CHAT_ID="-100xxxxxxxxxx"
TELEGRAM_TOPIC_ID="365"   # ID của Topic trong Forum Group (nếu có)

# Text-to-Speech (TTS) cho Audio Podcast & Sách nói
TTS_ENGINE="zerotts"       # "zerotts" (mặc định CPU real-time 48kHz), "vieneu" (on-device 48kHz) hoặc "vbee" (Cloud API)
ZEROTTS_VOICE="maichi"     # Giọng Host mặc định ZeroTTS (maichi, giahuy, baotrang, kimoanh, quangminh, huuduc...)
VIENEU_VOICE="Minh Quân"   # Giọng Host mặc định VieNeu (Thái Sơn, Anh Khôi, Quỳnh Anh, Ngọc Huyền...)
# VIENEU_REF_AUDIO="covers/host_sample.wav"  # Tùy chọn: File âm thanh mẫu 3-8s để clone giọng (VieNeu)

# Vbee AIVoice TTS API (dự phòng khi cần dùng Cloud API của Vbee)
VBEE_APP_ID="your_vbee_app_id"
VBEE_APP_NAME="ebook-short"
VBEE_TOKEN="your_vbee_jwt_token"
VBEE_VOICE="hn_female_maiphuong_vdts_48k-fhg"
# VBEE_CALLBACK_URL="https://your-domain/vbee-callback"  # Tùy chọn: bot tự poll kết quả nên không bắt buộc

# Hậu kỳ audio podcast (mọi engine): highpass 60Hz + loudnorm 2 pass về -16 LUFS / -1.5 dBTP, MP3 mono 48kHz
# PODCAST_BITRATE="96"     # kbps, mặc định 96 (tập 40 phút vẫn dưới giới hạn 45MB của Telegram)

# Podcast YouTube nhiều người nói: nhận người nói theo giọng thật (sherpa-onnx, CPU)
# HEARO_DIARIZATION="auto"           # "off" để quay về phân vai từ chữ
# HEARO_DIARIZATION_THRESHOLD="0.5"  # lớn hơn → gộp giọng mạnh hơn (ít người nói hơn)
# HEARO_DIARIZATION_MODELS="~/.cache/hearo/diarization"   # nơi lưu model (~33 MB, tự tải lần đầu)
# WHISPER_MODEL="small.en"           # model phiên âm khi video không có phụ đề / bị 429
```

Các biến AICoworker ở trên cần được export vào environment của process; ứng
dụng không lấy cấu hình proxy từ `.env`.

### 2. Các tùy chọn Backend LLM

| Backend | Biến môi trường / Cấu hình | Model mặc định | Ghi chú |
|---|---|---|---|
| **Antigravity CLI (`agy`)** *(mặc định)* | Đã cài & đăng nhập `agy` (hoặc `LLM_PROVIDER=antigravity`) | `gemini-4-neon-medium` | Dùng trực tiếp phiên đăng nhập Antigravity trên máy; fallback tự động `gemini-4-carbon-medium`, `gemini-4-hydrogen-medium`. |
| **Google AI Studio** *(dự phòng)* | `LLM_PROVIDER=gemini`, `GEMINI_API_KEY` | `gemini-3.7-flash` | Đơn giản, tốc độ cao tại [aistudio.google.com](https://aistudio.google.com/apikey). |
| **Google Cloud Vertex AI** *(backup)* | `LLM_PROVIDER=vertex`, `GOOGLE_CLOUD_PROJECT` | `gemini-3.6-flash` | Cho enterprise/GCP. Cần `gcloud auth application-default login`. Region mặc định `global`. |
| **AICoworker proxy** *(tường minh)* | `LLM_PROVIDER=aicoworker`, `AICOWORKER_LLM_API_KEY` | `LLM_MODEL` | Endpoint mặc định `http://127.0.0.1:23334/v1`; có thể đặt `AICOWORKER_LLM_BASE_URL` và fallback models. |

Khi dùng AICoworker, Gateway phải đang chạy và mở LLM Proxy trên máy local.
Bắt buộc đặt `AICOWORKER_LLM_API_KEY` và `LLM_MODEL` trong environment của
process (không dùng `--model` để cấu hình proxy).
`AICOWORKER_LLM_FALLBACK_MODELS` là danh sách model phân tách bằng
dấu phẩy, được thử theo đúng thứ tự sau khi primary hết retry tạm thời. Backend
không retry lỗi 4xx cố định như authentication hoặc bad request. Nếu không đặt
`LLM_PROVIDER`, hành vi các backend hiện có vẫn giữ nguyên.

---

## Chạy độc lập cho cá nhân (Personal / Standalone Mode)

Dự án hoạt động hoàn toàn độc lập và tự chủ (self-contained), phục vụ nhu cầu đọc, dịch và học sâu cá nhân mà không phụ thuộc vào bất kỳ hệ thống phân phối hay quy trình xuất bản thương mại bên ngoài nào:

```
ebook-shortform/
├── inbox/               ← Thả sách tiếng Anh (.epub, .pdf) cần đọc vào đây
├── output/              ← Sách tóm tắt Shortform (*_short.epub), bản dịch (*.vi.epub)
│   ├── originals/       ← Lưu trữ bản gốc sau khi xử lý
│   └── podcasts/        ← File Podcast audio MP3 (nghe offline hoặc trên điện thoại)
├── covers/              ← Ảnh bìa sách tùy chọn (.jpg, .png)
└── logs/                ← Nhật ký xử lý theo ngày
```

### Bộ lệnh tiện ích cá nhân (`./run.sh`):

Script `./run.sh` tự động nhận diện virtualenv, nạp `.env` và cung cấp cú pháp rút gọn tiện lợi:

```bash
# 1. Kiểm tra trạng thái hệ thống, API keys và hàng đợi sách
./run.sh status

# 2. Tóm tắt chuyên sâu kiểu Shortform 1 cuốn sách
./run.sh summarize sach.epub
./run.sh summarize sach.pdf --max-lessons 2    # Tóm tắt thử 2 bài đầu

# 3. Dịch toàn văn 1 cuốn sách sang tiếng Việt
./run.sh translate sach.epub

# 4. Tạo Audio Podcast MP3 giọng tiếng Việt 48kHz từ sách tóm tắt
./run.sh podcast output/sach_short.epub --voice maichi

# 5. Xuất sách tóm tắt EPUB ra file Markdown (.md) cho Obsidian / Notion
./run.sh md output/sach_short.epub

# 6. Tự động xử lý hàng loạt mọi sách trong inbox/ đưa vào output/
./run.sh inbox
```

---

## Chi tiết các công cụ CLI cốt lõi

### 1. Dịch Ebook (`ebook-translate`)

Dịch toàn bộ cuốn sách từ tiếng Anh sang tiếng Việt:

```bash
ebook-translate sach.epub
# -> Tạo sach.vi.epub và sach.vi.glossary.json
```

**Mẹo**: Nên dịch thử 1–2 chương đầu để duyệt văn phong và glossary trước khi chạy cả cuốn:

```bash
ebook-translate sach.pdf --max-chapters 2
```

Các cờ tùy chọn phổ biến:
- `-o output.epub`: Chỉ định đường dẫn file đầu ra.
- `--model <id>`: Chỉ định model LLM (ví dụ: `gemini-4-neon-medium`, `gemini-4-carbon-high`, `deepseek-chat`).
- `--glossary file.json`: Sử dụng bảng thuật ngữ có sẵn thay vì để LLM tự trích xuất.
- `--cover bia.jpg`: Chỉ định ảnh bìa riêng.
- `--keep-workdir`: Giữ lại thư mục cache tạm `*.workdir` sau khi xuất bản.

---

### 2. Tóm tắt chuyên sâu (`ebook-summarize`)

Biến một cuốn sách dày cộp thành bộ microlearning chuyên sâu:

```bash
ebook-summarize sach.epub
# -> Tạo sach_short.epub, sach_short.analysis.json và sach_short.brief.json (tóm tắt 1 trang cho bot /quick)
```

#### Cấu trúc một cuốn sách tóm tắt Shortform:
1. **"Về cuốn sách này"**: Giới thiệu bối cảnh tác phẩm + **Tóm tắt 1 trang** (nắm toàn cảnh trước khi học từng bài).
2. **Các bài học chuyên sâu** (độ dài tỉ lệ với nguồn: ~0,4 từ Việt / từ gốc, trong khoảng 900–4.000 từ / bài). Mỗi bài biết "bản đồ" cả cuốn sách và các ý của bài trước để tránh lặp; số liệu / tên riêng không có trong nguồn bị phát hiện và sửa một lượt:
   - **Vì sao phần này quan trọng**: Đặt vấn đề và tính cấp thiết.
   - **Cơ chế hoạt động & Case studies**: Phân tích cặn kẽ logic vận hành, số liệu, bài học thực tế từ sách gốc.
   - **Góc nhìn thêm (Commentary)**: Hộp bình luận mở rộng, đối chiếu kiến thức của tác giả với các trường phái/tác phẩm kinh điển khác hoặc góc nhìn thị trường hiện đại.
   - **Giới hạn giả định & Phản biện (Assumptions & Limits)**: Những bối cảnh mà lời khuyên của tác giả có thể không còn phù hợp (chỉ viết khi có điều thực chất).
   - **Điểm cốt lõi**: Tóm tắt 3-5 ý đắt giá nhất.
   - **Bài tập thực hành**: 2–3 câu hỏi tự vấn phản tư + 1 hành động hành vi có thể làm ngay.
3. **"Tổng kết"**: Xâu chuỗi toàn bộ cuốn sách thành một hệ thống tư duy mạch lạc.

#### Chạy thử tóm tắt:
```bash
ebook-summarize sach.epub --max-lessons 2 --keep-workdir
```

#### Đo chất lượng trước/sau khi đổi prompt:
```bash
python scripts/eval_summary.py sach.epub output/sach_short.epub --out eval/sach.json
python scripts/eval_summary.py sach.epub output/sach_short.epub --judge   # thêm chấm điểm bằng LLM
```
Báo cáo gồm: tỉ lệ số liệu / tên riêng không bám nguồn, tỉ lệ độ dài, số "Điểm chính" trùng nhau giữa các bài và số cụm sáo rỗng.

---

## Tự động hóa Pipeline & Telegram

### 1. Dây chuyền tự động (`auto-pipeline.sh`)

Script Bash tự động hóa hoàn toàn quy trình xử lý hàng loạt sách:

```
[inbox/] ───► [processing/] ───► [output/] ───► [Telegram Group / Topic]
                     ▲                │
                     │                └───► [output/originals/] (Lưu trữ bản gốc)
                     └─── Cache workdir (tự khôi phục nếu lỗi)
```

**Cách sử dụng**:
1. Copy các file sách (`.epub`, `.pdf`) vào thư mục `inbox/`.
2. Khởi chạy pipeline:
   ```bash
   ./auto-pipeline.sh
   ```
3. Các cờ bổ sung:
   ```bash
   ./auto-pipeline.sh --model gemini-4-carbon-high    # Dùng Gemini 4 Carbon (High)
   ./auto-pipeline.sh --dry-run                # Chỉ xem danh sách file cần xử lý
   ```
4. Sau khi hoàn thành, file `.epub` tóm tắt sẽ nằm tại `output/`, bản gốc được chuyển sang `output/originals/`, nhật ký ghi lại ở `logs/YYYY-MM-DD.md`, và file tự động được gửi tới Telegram Topic nếu cấu hình `.env`.

---

### 2. Gửi file tới Telegram (`scripts/send_to_telegram.py`)

Công cụ dòng lệnh tiện ích dùng để gửi file EPUB hoặc tài liệu tới nhóm Telegram qua Bot API, hỗ trợ cả Telegram Forum Topics:

```bash
# Gửi 1 hoặc nhiều file (lấy token và chat id từ .env)
python scripts/send_to_telegram.py output/sach_short.epub

# Gửi kèm caption định dạng HTML
python scripts/send_to_telegram.py output/sach_short.epub \
    --caption "📚 <b>Tên Sách</b>\nTóm tắt chuyên sâu kiểu Shortform"
```

---

### 3. Telegram Book Bot Chuyên Biệt (`scripts/telegram_inbound_bot.py`)

Dịch vụ chạy ngầm 24/7 trên macOS biến Telegram (`@ebookshort_bot`) thành **Trung tâm Tiếp nhận, Dịch thuật Toàn văn & Tóm tắt Sách Chuyên sâu kiểu Shortform**:

- 📥 **Menu 1-chạm theo loại nội dung** (nhãn thống nhất: 📘 tóm tắt chữ · 🎧 audio · 📖 dịch):
  - **Sách gốc** `.epub`/`.pdf`: `📘 Tóm tắt Shortform` · `🎧 Podcast nhanh ~10'` · `🎧 Podcast chuyên sâu ~25'` · `📖 Dịch toàn văn` · `➕ Tuỳ chọn khác` (Dịch + Tóm tắt, Đọc thử 1 chương). Podcast sách được dựng từ bản tóm tắt Shortform.
  - **Sách đã xử lý** (`_short`, `.vi`): podcast nhanh / chuyên sâu, `📘 Tóm tắt 1 trang`, `💬 Hỏi đáp` (mở ô nhập câu hỏi).
  - **Link YouTube**: `🎧 Nghe bản dịch đầy đủ` (đổi giọng theo người nói + phản biện cuối tập, có chapter), `🎧 Podcast tóm tắt`, `📖 Bản dịch chữ`, `📑 Chọn chương`.
    - **Chọn nhiều chương bằng nút**: bấm `📑 Chọn chương` → bấm từng chương để chọn/bỏ chọn (✅ = đã chọn; có thể chọn chương rời rạc) → `↔️ Lấp đầy a-b` (chọn luôn các chương nằm giữa chương nhỏ nhất và lớn nhất đã chọn) · `♻️ Bỏ chọn` (xoá hết) → `✅ Xong (N chương)` → chọn định dạng. Danh sách hiện tối đa 18 chương; video dài hơn thì gõ chữ như bên dưới.
    - **Chọn chương bằng cách gõ kèm link**: `ch8` (một chương) · `ch 9-11` hoặc `chương 9 đến 11` (dải) · `ch 9,10,11` hoặc `chương 2 + 5` (rời rạc) · `45:48-53:04` (cắt theo thời gian). Kèm từ khoá hành động (“tóm tắt”, “podcast”...) thì bot xếp hàng ngay, không hiện menu. Chương rời rạc được cắt thành các đoạn riêng. CLI tương đương: `scripts/make_yt_full_podcast.py --chapter "3-5"`.
  - **Link bài báo**: `🎧 Nghe toàn văn`, `🎧 Podcast tóm tắt`, `📖 Bản dịch chữ`.
  - Có thể gõ kèm caption / reply bằng chữ (“tóm tắt”, “dịch”, “podcast chuyên sâu”, “đọc thử”...) để bỏ qua menu.
- 💬 **8 lệnh chính** (gõ `/` để hiện gợi ý):
  - `/menu` — Card trạng thái + nút tới Thư viện, Gợi ý sách, Apple Podcasts, Cài đặt, Trạng thái.
  - `/library` — Thư viện sách đã xử lý, bấm để nhận lại file EPUB (có phân trang).
  - `/quick <tên sách>` — Tóm tắt 1 trang ngay trong chat.
  - `/ask <câu hỏi>` — Hỏi đáp về sách (reply vào file, hoặc bấm `💬 Hỏi đáp`).
  - `/recommend` — Gợi ý sách tuần này (có nút mở danh sách muốn đọc).
  - `/rss` — Link RSS riêng cho Apple Podcasts / CarPlay.
  - `/settings` — Một màn hình cho giọng đọc, engine, tốc độ, model, chế độ khi nhận file, cắt quảng cáo.
  - `/status` — Hàng đợi và thống kê thư viện.
  - Lệnh quản trị (`/jobs`, `/job`, `/retry`, `/review`, `/cancel`, `/heal`, `/heallog`, `/cover`...) chỉ hiện trong chat riêng của admin. Lệnh cũ (`/voice`, `/engine`, `/speed`, `/model`, `/mode`, `/translate`, `/summarize`, `/podcast`...) vẫn dùng được.
- 🎧 **Chất lượng audio**: mỗi file gửi đi kèm dòng kiểm tra `⏱ thời lượng · LUFS` (cảnh báo nếu thời lượng lệch nhiều so với kịch bản hoặc có khoảng lặng dài). Tập podcast đầy đủ có chapter (Giới thiệu · Nội dung gốc · Phản biện) hiện trong Apple Podcasts, và show notes RSS có ý chính + mốc chương.
- 📢 **Tự động đồng bộ 2 chiều**: Xuất bản phẩm hoàn tất đều được gửi về chat riêng của người gửi và gửi bản sao tới nhóm thảo luận. Đồng thời, bot tự động theo dõi thư mục `output/` để thông báo khi có file mới được biên soạn từ máy Mac.

```bash
# Quản lý dịch vụ bot ngầm bằng launchd (không cần mở Terminal hay IDE):
./scripts/setup_schedule.sh bot-install    # Cài đặt và bật bot chạy ngầm 24/7
./scripts/setup_schedule.sh bot-status     # Xem trạng thái daemon đang chạy
./scripts/setup_schedule.sh bot-logs       # Xem trực tiếp nhật ký hoạt động của bot
./scripts/setup_schedule.sh bot-uninstall  # Dừng và gỡ bỏ bot daemon

# Quản lý chung cả lịch chạy pipeline tự động 12:10 hàng ngày & Bot 24/7:
./scripts/setup_schedule.sh status         # Xem trạng thái tổng quan các dịch vụ
./scripts/setup_schedule.sh install-all    # Kích hoạt toàn bộ lịch tự động & Bot
```

---

### 4. Tạo Audio Podcast Tóm Tắt Sách (`scripts/generate_podcast.py`)

Quy trình tự động hóa sản xuất nội dung âm thanh từ sách tóm tắt bằng sự kết hợp giữa **Gemini AI** và **ZeroTTS** (mặc định CPU real-time) / **VieNeu-TTS v3 Turbo** / **Vbee AIVoice**:

1. **Biên kịch Podcast thông minh**: Gemini đóng vai trò Host/Producer chuyên nghiệp, phân tích tài liệu tóm tắt và chuyển thể thành **kịch bản nói đơn thoại (Solo Podcast Script)** kéo dài 8–12 phút (hoặc bản chuyên sâu 20–30 phút với `--deep`). Văn phong đàm thoại gần gũi, mở đầu cuốn hút, xâu chuỗi bài học thành câu chuyện liền mạch và đúc kết hành động thực tiễn.
2. **Chuyển đổi âm thanh chất lượng cao 48kHz (ZeroTTS - Mặc định)**:
   - **Tốc độ thời gian thực trên CPU**: RTF ~ 0.50x, độ trễ chunk đầu tiên chỉ ~70ms mà không cần GPU rời.
   - **Độ chính xác vượt trội**: WER chỉ **1.03%** (thấp hơn 4 lần so với các mô hình trước), tự động chuẩn hóa ngày tháng, giờ giấc, số tiền, từ viết tắt và đọc từ tiếng Anh mượt mà (code-switching).
   - **8 giọng đọc tuyển chọn 48kHz**: Phủ đầy đủ các tông giọng (Mai Chi, Bảo Trang, Kim Oanh, Hà My, Gia Huy, Hữu Đức, Quang Minh, Tiến Đạt).
   - **Cơ chế fallback thông minh**: Tự động chuyển tiếp linh hoạt giữa ZeroTTS ↔ VieNeu-TTS ↔ Vbee Cloud API.
3. **Phân phối tức thì**: Xuất MP3 mono 48kHz (mặc định 96kbps, đổi bằng `PODCAST_BITRATE`), chuẩn hoá âm lượng -16 LUFS, lưu vào `output/podcasts/` và tùy chọn đẩy thẳng lên kênh/topic Telegram. Tài liệu dài được cô đọng theo từng phần (không cắt bỏ phần giữa), kịch bản bị lệch độ dài hoặc dính cụm sáo rỗng được sửa một lượt.

#### Cách sử dụng từ dòng lệnh:

```bash
# Xem danh sách giọng đọc hỗ trợ (ZeroTTS, VieNeu & Vbee)
python scripts/generate_podcast.py --list-voices

# Tạo Podcast MP3 bằng ZeroTTS mặc định (Host Mai Chi) và tự động gửi tới Telegram
python scripts/generate_podcast.py output/Remote_Office_Not_Required_short.epub --telegram

# Chọn giọng Host ZeroTTS bằng tên hoặc alias:
python scripts/generate_podcast.py output/Remote_Office_Not_Required_short.epub --voice maichi       # Mai Chi (Nữ nhẹ nhàng - Mặc định)
python scripts/generate_podcast.py output/Remote_Office_Not_Required_short.epub --voice giahuy       # Gia Huy (Nam trầm ấm)
python scripts/generate_podcast.py output/Remote_Office_Not_Required_short.epub --voice baotrang     # Bảo Trang (Nữ tin tức)
python scripts/generate_podcast.py output/Remote_Office_Not_Required_short.epub --voice quangminh    # Quang Minh (Nam dứt khoát)

# Tạo Podcast Chuyên Sâu (Deep Dive 20-30 phút):
python scripts/generate_podcast.py output/Remote_Office_Not_Required_short.epub --deep --voice giahuy

# Tùy chọn chuyển sang engine VieNeu-TTS (hỗ trợ voice cloning):
python scripts/generate_podcast.py output/Remote_Office_Not_Required_short.epub --engine vieneu --voice "Thái Sơn"
python scripts/generate_podcast.py output/Remote_Office_Not_Required_short.epub --engine vieneu --ref-audio "covers/my_voice.wav"

# Tùy chọn sử dụng Vbee Cloud API:
python scripts/generate_podcast.py output/Remote_Office_Not_Required_short.epub --engine vbee --voice maiphuong
```

#### Bảng tra cứu giọng đọc ZeroTTS tiêu biểu (48kHz CPU Real-time):

| Mã giọng | Tên Host | Giới tính | Phong cách / Điểm mạnh |
|:---|:---|:---|:---|
| `maichi` | **Mai Chi** | Nữ *(Mặc định)* | Trẻ trung, kể chuyện nhẹ nhàng, truyền cảm, phong cách podcast thân thiện |
| `giahuy` | **Gia Huy** | Nam | Trẻ trung, kể chuyện trầm ấm, sâu lắng, cực kỳ thích hợp cho sách tư duy |
| `baotrang` | **Bảo Trang** | Nữ | Trưởng thành, tin tức, rõ ràng, trung tính, đọc báo & tài liệu học thuật |
| `kimoanh` | **Kim Oanh** | Nữ | Trung niên, kể chuyện ấm áp, diễn cảm sâu sắc |
| `quangminh` | **Quang Minh** | Nam | Trẻ trung, tin tức, rõ ràng, dứt khoát, năng động |
| `huuduc` | **Hữu Đức** | Nam | Lớn tuổi, kể chuyện trầm, điềm đạm, phong cách cố vấn/chuyên gia |
| `hamy` | **Hà My** | Nữ | Trẻ trung, âm vực cao, giàu biểu cảm |
| `tiendat` | **Tiến Đạt** | Nam | Trẻ trung, bình luận, sôi nổi, năng lượng cao |

#### Bảng tra cứu giọng đọc VieNeu tiêu biểu (On-device 48kHz):

| Tên Host / Mã | Vùng miền / Phong cách | Điểm mạnh nổi bật |
|:---|:---|:---|
| **Minh Quân** | Nam - Miền Bắc *(Mặc định)* | Tự nhiên, đàm thoại sinh động, phong cách podcast hiện đại |
| **Thái Sơn** | Nam - Miền Nam | Trầm ấm, truyền cảm, cực kỳ thích hợp cho Audiobook |
| **Anh Khôi** | Nam - Miền Bắc | Sâu lắng, đĩnh đạc, đọc sách kỹ năng & triết lý sống |
| **Quỳnh Anh** | Nữ - Miền Bắc | Diễn cảm, rõ ràng, giàu cảm xúc |
| **Ngọc Huyền** | Nữ - Miền Bắc | Tự nhiên, phong cách talkshow/podcast thanh lịch |
| **Thục Đoan** | Nữ - Miền Nam | Kể chuyện dịu dàng, êm ái miền Nam |
| **Quang Sơn** | Nam - Miền Trung (Huế) | Tự nhiên, truyền cảm âm sắc miền Trung |

#### Podcast YouTube nhiều người nói (`scripts/make_yt_full_podcast.py`, nút "🎧 Nghe bản dịch đầy đủ")

Đọc trọn nội dung video bằng nhiều giọng, mỗi người nói một giọng, cuối tập có phần phản biện:

1. **Transcript có mốc thời gian**: phụ đề YouTube (mốc từng từ với auto-caption), hoặc Whisper khi video không có phụ đề / YouTube trả 429.
2. **Nhận người nói theo giọng thật**: tải audio, tách người nói bằng sherpa-onnx (pyannote segmentation + WeSpeaker), đo cao độ để biết giọng nam/nữ và tách cụm giọng bị lẫn nam/nữ (hay gặp khi có nhạc nền hoặc giọng AI). Nhận giọng mất khoảng 6 phút cho mỗi giờ audio và được cache trong `processing/diarization/`. Lỗi thì tự quay về phân vai từ chữ (dấu `>>` của phụ đề hoặc LLM, với danh sách vai dựng trước để mã người nói không đổi giữa các đoạn).
3. **Bỏ câu đệm** ("Yeah.", "Right.") chen giữa lượt dài của cùng một người.
4. **Dịch kiểu văn nói**: không chèn thuật ngữ tiếng Anh trong ngoặc, xưng hô theo bảng vai (giới tính, vai trò), giữ chính tả tên riêng thống nhất giữa các đoạn.
5. **Dàn giọng**: người nói nhiều nhận giọng riêng trước; khi hết giọng (ZeroTTS có 4 giọng mỗi giới), vai phụ dùng lại giọng không trùng với lượt kề; giọng dẫn luôn khác mọi giọng nội dung. Khoảng nghỉ giữa các lượt thay đổi theo nhịp đối đáp.
6. **Phản biện tỉ lệ với nội dung** (khoảng 25% độ dài, 800–3.500 ký tự); chapter theo chương YouTube nếu có; show notes liệt kê người nói → giọng.

```bash
# Xem trước dàn vai và bản dịch mẫu, không TTS
python scripts/make_yt_full_podcast.py --url "https://www.youtube.com/watch?v=..." --chapter "" --dry-run --no-telegram

# Chỉ định giọng thủ công (mặc định tự chọn theo giới tính)
python scripts/make_yt_full_podcast.py --url "..." --chapter "3-5" --speaker-voice "S1=giahuy,S2=baotrang" --narrator-voice maichi --engine zerotts
```

Trên Telegram, màn hình "Xác nhận dàn giọng" hiện % thời lượng nói, câu mẫu đầu tiên và giới tính (đo từ giọng hay AI đoán) của từng vai để bạn soát trước khi render.

---

### 5. Bộ tóm tắt chuyên sâu Philip Fisher (`scripts/generate_fisher_summaries.py`)

Kịch bản chuyên biệt tạo trọn bộ sách tóm tắt chuyên sâu về triết lý đầu tư tăng trưởng của **Philip A. Fisher**:

- **Cuốn 1**: *Common Stocks and Uncommon Profits and Other Writings* (Cổ phiếu thường, Lợi nhuận phi thường) — 8 bài học chuyên sâu (15 tiêu chí chọn cổ phiếu tăng trưởng, phương pháp Lời đồn đại - Scuttlebutt, 5 quy tắc khi mua, khi nào nên bán và khi nào không nên bán...).
- **Cuốn 2**: *Paths to Wealth Through Common Stocks* (Những con đường dẫn đến của cải qua cổ phiếu thường) — 7 bài học chuyên sâu (vai trò R&D, lạm phát và sức mua dài hạn, phân biệt đầu cơ và đầu tư, tìm kiếm công ty tăng trưởng vượt bậc...).
- **Tuyển tập Master Omnibus**: Kết hợp toàn diện cả 2 tác phẩm thành một cuốn bách khoa toàn thư duy nhất về Đầu tư Tăng trưởng, bổ sung ảnh bìa nghệ thuật chất lượng cao, đối chiếu sâu sắc với Warren Buffett ("85% Graham & 15% Fisher"), Charlie Munger, Peter Lynch, Benjamin Graham và thị trường chứng khoán Việt Nam.

**Khởi chạy**:
```bash
python scripts/generate_fisher_summaries.py
```

---

### 6. Tiện ích bổ trợ

- **Trích xuất EPUB sang Markdown (`scripts/export_epub_to_md.py`)**:
  ```bash
  python scripts/export_epub_to_md.py output/sach_short.epub
  # -> Tạo output/sach_short.md gom trọn vẹn nội dung sách
  ```
- **Gửi tài liệu sang Telegram độc lập (`scripts/send_to_telegram.py`)**:
  ```bash
  python scripts/send_to_telegram.py output/sach_short.epub --caption "📚 Sách tóm tắt mới"
  ```

### 7. Phát podcast khi Mac tắt (Cloudflare R2)

Mặc định `PODCAST_SERVER_BASE_URL` trỏ về chính máy Mac qua Cloudflare Tunnel, nên Mac tắt/ngủ là Apple Podcasts không tải được feed lẫn MP3. Giải pháp: đặt kênh trên **Cloudflare R2** — mỗi lần tạo tập, MP3 + `feed.xml` được đẩy lên R2 và `podcast.homnayai.com` phục vụ trực tiếp từ đó (Mac chỉ cần bật lúc *tạo* tập, không cần bật lúc *nghe*). URL feed giữ nguyên nên Apple Podcasts không phải đăng ký lại.

1. Cloudflare → R2 → **Manage API Tokens** → tạo token *Object Read & Write* cho bucket, rồi điền 4 biến vào `.env`: `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET` (xem `.env.example`).
2. Kiểm tra và backfill:
   ```bash
   python -m ebook_translator.core.podcast_cloud --check      # credentials, bucket, ai đang phục vụ feed
   python -m ebook_translator.core.podcast_cloud --dry-run    # xem sẽ upload gì
   python -m ebook_translator.core.podcast_cloud              # upload thật (feed ghi sau cùng)
   ```
3. Chuyển hostname sang R2: xoá bản ghi CNAME tunnel của `podcast.homnayai.com`, rồi R2 → bucket → **Settings → Custom Domains** → thêm `podcast.homnayai.com` (gián đoạn vài phút, Apple Podcasts tự thử lại).
4. Chạy lại `--check`: dòng "Feed công khai đang được phục vụ bởi" phải là **R2**. Kiểm thêm `curl -I -H 'Range: bytes=0-1' https://podcast.homnayai.com/audio/<file>.mp3` trả `206`.
5. Dừng tunnel không còn dùng: `launchctl unload ~/Library/LaunchAgents/com.mktmda.podcast-tunnel.plist`.

Lưu ý: nếu ổ `/Volumes/Media 1Tb` chưa mount, việc đồng bộ tự bỏ qua để không đẩy feed rỗng lên R2; lỗi đồng bộ được báo qua Telegram (tối đa 1 lần/giờ). Feed được cache 5 phút, tập mới hiện trong ≤ 5 phút sau khi tạo xong.

### 8. Đồng bộ epub tóm tắt sang Apple Books (iCloud)

Apple Books không đọc MOBI/AZW3 — epub do pipeline tạo ra chính là định dạng đúng. Bật dịch vụ nền để mọi epub mới trong `output/` tự được copy vào thư mục iCloud Books, rồi iCloud đẩy sang iPhone/iPad/Mac (Telegram vẫn gửi như cũ):

```bash
./scripts/setup_schedule.sh books-dry-run   # xem trước sẽ copy gì
./scripts/setup_schedule.sh books-install   # bật dịch vụ nền (WatchPaths output/ + quét mỗi 5 phút)
./scripts/setup_schedule.sh books-run       # copy ngay bây giờ
./scripts/setup_schedule.sh books-status
```

- Cần bật iCloud cho Books: iPhone **Cài đặt → Apple ID → iCloud → Books**; Mac **System Settings → Apple ID → iCloud → Drive**.
- Mỗi epub chỉ được copy một lần (`logs/.books_synced.json`) nên sách bạn xoá trong Books không tự hiện lại; build lại bản mới (kích thước/thời gian đổi) sẽ được copy lại. Đổi thư mục đích bằng `APPLE_BOOKS_DIR` trong `.env`.
- Nếu log `logs/books_sync.stderr.log` báo `Operation not permitted`, cấp *Full Disk Access* cho `/bin/zsh` hoặc python trong `.venv-mac` (System Settings → Privacy & Security).
- `dc:identifier` của epub giờ ổn định giữa các lần build, để Books nhận ra đúng một cuốn khi bạn tạo lại.

---

## Ảnh bìa & Xử lý hình ảnh

- **Kiểm định bằng LLM Vision**: Nhiều file EPUB trích xuất từ Calibre thường lấy nhầm một trang scan mục lục hoặc hình ảnh nhỏ đầu trang làm ảnh bìa. Tool tự động gửi ảnh bìa qua LLM Vision để thẩm định tính xác thực. Nếu ảnh không phải là bìa sách thật, tool sẽ bỏ qua để tránh xuất ra ebook có trang bìa xấu.
- **Chỉ định bìa ngoài**: Sử dụng cờ `--cover anh_bia.jpg` (hỗ trợ `.jpg`, `.png`, `.webp`, `.gif` — tự động chuyển đổi sang JPEG chuẩn EPUB3).

---

## Cấu trúc mã nguồn

```
ebook-shortform/
├── auto-pipeline.sh                # Script Bash điều phối dây chuyền tự động
├── pyproject.toml                  # Khai báo dependency và CLI entrypoints
├── .env.example                    # File mẫu cấu hình biến môi trường, Telegram & Vbee
├── inbox/                          # Thư mục chứa sách đầu vào chờ xử lý
├── processing/                     # Thư mục xử lý tạm thời kèm cache
├── output/                         # Thư mục chứa file EPUB tóm tắt hoàn chỉnh
│   ├── originals/                  # Lưu trữ file sách gốc đã xử lý
│   └── podcasts/                   # Lưu trữ kịch bản TXT và file âm thanh Podcast MP3
├── logs/                           # Nhật ký xử lý theo ngày (Markdown)
├── covers/                         # Thư mục lưu trữ ảnh bìa tùy chỉnh
├── .agents/
│   └── skills/
│       └── shortform_reading/      # Bộ kỹ năng phân tích và bẻ khóa sách kiểu Shortform
├── scripts/
│   ├── generate_podcast.py         # Biên soạn kịch bản & tạo Podcast MP3 bằng Vbee TTS
│   ├── telegram_inbound_bot.py     # Bot Telegram 2 chiều chạy ngầm 24/7
│   ├── setup_schedule.sh           # Bộ cài đặt và quản trị launchd daemon macOS
│   ├── com.mktmda.ebook-telegram-bot.plist # File cấu hình launchd cho Telegram Bot
│   ├── com.mktmda.ebook-shortform.plist    # File cấu hình launchd cho lịch tóm tắt tự động
│   ├── export_epub_to_md.py        # Tiện ích chuyển đổi EPUB sang Markdown
│   ├── send_to_telegram.py         # Utility gửi tài liệu tới Telegram Topic qua Bot API
│   └── generate_fisher_summaries.py # Pipeline tóm tắt bộ tác phẩm Philip Fisher
└── src/
    └── ebook_translator/
        ├── cli.py                  # CLI dịch thuật (ebook-translate)
        ├── cli_summarize.py        # CLI tóm tắt Shortform (ebook-summarize)
        ├── models.py               # Data models: Book, Chapter, ImageAsset, TocEntry
        ├── readers/
        │   ├── loader.py           # Bộ nạp tập trung cho EPUB và PDF
        │   ├── epub_reader.py      # Trích xuất cấu trúc EPUB
        │   ├── pdf_reader.py       # Trích xuất PDF text & bookmark (PyMuPDF)
        │   └── ocr.py              # Nhận diện trang scan và OCR bằng LLM Vision
        ├── core/
        │   ├── cover.py            # Thẩm định & chuẩn hóa ảnh bìa sách
        │   ├── segmenter.py        # Chia cắt nội dung thành các chunk dịch logic
        │   ├── glossary.py         # Xây dựng và quản lý từ điển thuật ngữ EN -> VI
        │   ├── translator.py       # Dịch nội dung và tiêu đề mục lục
        │   ├── summarizer.py       # Phân tích, chia bài và biên soạn Shortform
        │   ├── cache.py            # Quản lý bộ nhớ đệm tiếp tục công việc
        │   └── llm.py              # Client tích hợp Gemini AI Studio & Vertex AI
        └── writers/
            └── epub_writer.py      # Đóng gói và xuất file chuẩn EPUB3
```

---

## License

Phát triển bởi đội ngũ và đóng góp cộng đồng. Mã nguồn phát hành dưới giấy phép MIT.
