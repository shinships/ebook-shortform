# Plan: sửa cách đọc độ phân giải 1080p

## Hiện trạng và giới hạn

- Người dùng nghe cụm “độ phân giải 1080p” thành “1080 phút”. Chưa có file audio, job hoặc engine cụ thể để xác định chính xác nguồn lỗi.
- `prepare_tts_text()` trong `src/ebook_translator/core/tts.py` là lớp chuẩn bị văn bản dùng chung; `call_tts()` và `render_multivoice()` đều đi qua đây. ZeroTTS còn gọi `normalize_vi_text()` khi chia đoạn và tổng hợp.
- Probe text-only bằng ZeroTTS cài trong `.venv`: `normalize_vi_text("độ phân giải 1080p")` cho ra “độ phân giải một nghìn không trăm tám mươi p”, **không** cho ra “phút”. Vì vậy chưa thể quy lỗi cho ZeroTTS; script đầu vào, engine khác hoặc diễn giải âm thanh vẫn cần kiểm tra.

## Các bước triển khai sau khi duyệt plan

1. **Tái hiện từ đúng ca lỗi.** Lấy tên job, engine thực tế (kể cả fallback), file audio và đoạn script trước `prepare_tts_text()`; đối chiếu text ở bốn điểm: bản dịch/kịch bản, sau tiền xử lý, sau chuẩn hoá/chia đoạn engine, âm thanh. Nếu script đã ghi “phút”, sửa nguồn sinh script thay vì thêm regex TTS.
2. **Khoanh phạm vi sửa.** Nếu đầu vào vẫn là `1080p`, thêm quy tắc token độ phân giải có ngữ cảnh vào `apply_pronunciation_rules()`/`prepare_tts_text()` để TTS nhận chuỗi dễ đọc, chẳng hạn “một nghìn không trăm tám mươi pi” hoặc cách phát âm được người dùng chốt sau khi nghe mẫu. Không sửa transcript hiển thị hay văn bản lưu trữ. Đảm bảo đường đơn giọng, đa giọng và engine fallback đều dùng cùng quy tắc; tránh chuẩn hoá hai lần gây biến dạng.
3. **Regression test.** Test `720p`, `1080p`, `4K`, chữ hoa/thường, dấu câu, lặp tiền xử lý; test âm tính cho “10 phút”, tên/mã chứa p, URL, và trường hợp ký tự p đứng riêng. Kiểm tra `_segment_for_engine()` và các đường render đi vòng qua `call_tts()`.
4. **Xác nhận đầu ra thực.** Render đoạn ngắn bằng engine của job lỗi, nghe để xác nhận không còn “phút”, rồi soát trường hợp thời lượng thật. Kiểm tra cache/đầu ra cũ và chỉ tái tạo phần audio bị ảnh hưởng nếu cần; không coi text test là bằng chứng về phát âm thực tế.

## Hoàn thành khi

- Xác định được tầng gây lỗi bằng ca tái hiện, không đoán từ tên engine.
- Test tiền xử lý và đường render liên quan đạt; nghe mẫu “độ phân giải 1080p” đúng cách đã chọn, còn “10 phút” không bị đổi.
- Transcript gốc không đổi; audio cũ không bị dùng lại như bằng chứng cho bản sửa.

**Phạm vi hiện tại:** chỉ lập kế hoạch, chưa sửa mã hoặc render audio.
