# Sửa lỗi thông báo "Podcast Feed đã tự động cập nhật" lặp mỗi 30 phút

## Context

Bot Telegram gửi cùng một thông báo mỗi 30 phút (08:00, 08:30, 09:00…):
"Tổng: 124 tập (trước: 124) — Tập mới: The_Laws_of_Simplicity_2012_John_podcast_tinh_gon."

**Nguyên nhân (đã xác minh):** `daily_podcast_sync_loop` trong
`scripts/telegram_inbound_bot.py:5381` tự quét MP3 bằng bộ lọc riêng (chỉ `size >= 100KB`),
còn feed thật do `scan_podcast_episodes()` trong
`src/ebook_translator/core/podcast_rss.py:589` tạo ra với nhiều bộ lọc hơn
(thời lượng `< MIN_EPISODE_DURATION_SECONDS` = 180s, trùng tiêu đề, trùng canonical stem,
`ignored_patterns`). File `..._podcast_tinh_gon.mp3` dài 147s → bị feed loại, nhưng vòng lặp
bot vẫn coi là "mới chưa có trong feed" → regen feed (124 → 124) → gửi thông báo → lặp lại vô hạn.
Bất kỳ file nào bị feed lọc bỏ (quá ngắn, trùng lặp) đều gây lỗi tương tự.

**Mục tiêu:** chỉ thông báo khi feed.xml thực sự có thêm tập; không đổi quy tắc lọc của feed.

## Thay đổi

### 1. `src/ebook_translator/core/podcast_rss.py` — thêm helper dùng chung
- `feed_enclosure_filenames(feed_path: Path) -> set[str]`: parse feed.xml, lấy tên file từ
  `enclosure@url` (phần sau `/audio/`, bỏ query `?v=...`, `urllib.parse.unquote`). Trả `set()` nếu
  file không tồn tại; để exception parse lan ra cho caller xử lý.
  (Chuyển nguyên logic đang nằm ở `telegram_inbound_bot.py:5421-5431` sang đây.)
- `feed_eligible_filenames() -> set[str]`: `{ep["filename"] for ep in scan_podcast_episodes()}` —
  nguồn sự thật duy nhất về file nào được vào feed.

### 2. `scripts/telegram_inbound_bot.py` — `daily_podcast_sync_loop`
- Thay khối "Quét file MP3 hiện có trên đĩa" (glob + `>= 100KB`, dòng ~5433-5444) bằng:
  `existing = feed_enclosure_filenames(feed_path)`, `eligible = feed_eligible_filenames()`,
  `new_files = eligible - existing`, `deleted_files = existing - eligible`.
- Sau khi gọi `update_podcast_feed()`: tính lại danh sách tập mới **từ feed thật**:
  `actually_added = feed_enclosure_filenames(result_path) - old_filenames`
  (`old_filenames` lấy trước khi regen). Dùng `actually_added` (sorted) thay cho
  `new_episode_titles` khi dựng tin nhắn; chỉ gửi nếu `actually_added` không rỗng.
  → Lớp bảo vệ thứ hai: dù bộ lọc có lệch lần nữa, không bao giờ gửi thông báo khi feed không đổi.
- `old_count`/`new_count` giữ nguyên cách tính (hoặc dùng `len()` của 2 set).
- Giữ nguyên full-sync hàng ngày và `time.sleep(1800)`.

### 3. Test mới `tests/test_podcast_feed_sync.py`
- `feed_enclosure_filenames`: dựng feed.xml tạm (tmp_path) với URL có `%20`/`?v=123` → trả đúng tên file; file không tồn tại → `set()`.
- Kịch bản lỗi: monkeypatch `scan_podcast_episodes` trả về list không chứa file ngắn, đặt file ngắn
  trên đĩa → `feed_eligible_filenames()` không chứa nó → `new_files` rỗng.
- Nếu tách được phần dựng/quyết định gửi tin thành hàm thuần (vd. `build_feed_update_message(old: set, new: set, new_count, old_count) -> str | None`) thì test: `old == new` → `None`; có thêm file → message chứa tên file.

## Không làm
- Không đổi `MIN_EPISODE_DURATION_SECONDS` hay luật dedupe trong `scan_podcast_episodes`.
- Không thêm file trạng thái persist (feed.xml đã đóng vai trò đó).

## Verification
1. `uv run pytest tests/test_podcast_feed_sync.py tests/test_podcast_description.py -q`
2. Kiểm tra thủ công với dữ liệu thật:
   ```
   PYTHONPATH=src uv run python -c "from ebook_translator.core.podcast_rss import *; e=feed_eligible_filenames(); f=feed_enclosure_filenames(PODCASTS_DIR/'feed.xml'); print(e-f, f-e)"
   ```
   Kỳ vọng in `set() set()` (file `tinh_gon` 147s không còn xuất hiện).
3. Khởi động lại bot, theo dõi log `[PodcastSync]` qua ≥1 chu kỳ 30 phút: không có dòng
   "Phát hiện … file MP3 mới" và không có tin nhắn Telegram lặp.
