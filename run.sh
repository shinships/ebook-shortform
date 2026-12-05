#!/usr/bin/env bash
# =============================================================================
# run.sh — Trình điều khiển đa năng cá nhân Hearo
#
# Biến sách, bài viết và video thành tóm tắt microlearning và audio podcast
# =============================================================================
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Tự động nhận diện môi trường ảo Python
if [[ -n "${VIRTUAL_ENV:-}" && -x "${VIRTUAL_ENV}/bin/python" ]]; then
    VENV_BIN="${VIRTUAL_ENV}/bin"
elif [[ -x "$PROJECT_DIR/.venv-mac/bin/python" ]]; then
    VENV_BIN="$PROJECT_DIR/.venv-mac/bin"
elif [[ -x "$PROJECT_DIR/.venv/bin/python" ]]; then
    VENV_BIN="$PROJECT_DIR/.venv/bin"
elif command -v python3 >/dev/null 2>&1; then
    VENV_BIN="$(dirname "$(command -v python3)")"
else
    echo "❌ Không tìm thấy môi trường Python. Hãy cài đặt: python3 -m venv .venv && pip install -e ."
    exit 1
fi

PYTHON="$VENV_BIN/python"
if [[ -x "$VENV_BIN/hearo" ]]; then
    SUMMARIZE="$VENV_BIN/hearo"
else
    SUMMARIZE="$VENV_BIN/ebook-summarize"
fi
TRANSLATE="$VENV_BIN/ebook-translate"

# Nạp .env nếu có
if [[ -f "$PROJECT_DIR/.env" ]]; then
    set -a
    # shellcheck disable=SC1091
    source "$PROJECT_DIR/.env"
    set +a
fi

# Đảm bảo các thư mục cá nhân luôn sẵn sàng
mkdir -p "$PROJECT_DIR/inbox" "$PROJECT_DIR/output" "$PROJECT_DIR/output/originals" "$PROJECT_DIR/output/podcasts" "$PROJECT_DIR/covers" "$PROJECT_DIR/logs"

usage() {
    echo "════════════════════════════════════════════════════════════════════"
    echo "  🎧 Hearo — Biến sách, bài viết & video thành Podcast cá nhân"
    echo "════════════════════════════════════════════════════════════════════"
    echo "Cách dùng: ./run.sh <lệnh> [tham số...]"
    echo ""
    echo "Các lệnh chính:"
    echo "  summarize <file> [args]  Tóm tắt sách chuyên sâu kiểu Shortform (.epub, .pdf)"
    echo "                           Ví dụ: ./run.sh summarize sach.epub"
    echo "                           Ví dụ thử nghiệm: ./run.sh summarize sach.epub --max-lessons 2"
    echo ""
    echo "  translate <file> [args]  Dịch toàn văn sách tiếng Anh sang tiếng Việt"
    echo "                           Ví dụ: ./run.sh translate sach.epub"
    echo ""
    echo "  podcast <file_short>     Tạo podcast audio MP3 từ sách tóm tắt"
    echo "                           Ví dụ: ./run.sh podcast output/sach_short.epub"
    echo "                           Tùy chọn: --voice maichi|giahuy --speed 1.15"
    echo ""
    echo "  md <file_short.epub>     Chuyển đổi sách tóm tắt EPUB sang file Markdown (.md)"
    echo "                           để lưu vào Obsidian, Notion hoặc đọc nhanh"
    echo "                           Ví dụ: ./run.sh md output/sach_short.epub"
    echo ""
    echo "  inbox                    Tự động tóm tắt toàn bộ file trong inbox/ và đưa vào output/"
    echo "                           Ví dụ: ./run.sh inbox"
    echo ""
    echo "  status                   Kiểm tra kết nối AI, thư mục inbox/ và output/"
    echo "════════════════════════════════════════════════════════════════════"
    exit 1
}

CMD="${1:-help}"
shift || true

case "$CMD" in
    summarize|sum)
        if [[ $# -lt 1 ]]; then
            echo "❌ Thiếu đường dẫn file sách. Cú pháp: ./run.sh summarize <file.epub|file.pdf> [options]"
            exit 1
        fi
        "$SUMMARIZE" "$@"
        ;;

    translate|trans)
        if [[ $# -lt 1 ]]; then
            echo "❌ Thiếu đường dẫn file sách. Cú pháp: ./run.sh translate <file.epub|file.pdf> [options]"
            exit 1
        fi
        "$TRANSLATE" "$@"
        ;;

    podcast|pod)
        if [[ $# -lt 1 ]]; then
            echo "❌ Thiếu file sách tóm tắt. Cú pháp: ./run.sh podcast <file_short.epub> [options]"
            exit 1
        fi
        "$PYTHON" "$PROJECT_DIR/scripts/generate_podcast.py" "$@"
        ;;

    md|markdown)
        if [[ $# -lt 1 ]]; then
            echo "❌ Thiếu file epub tóm tắt. Cú pháp: ./run.sh md <file_short.epub>"
            exit 1
        fi
        "$PYTHON" "$PROJECT_DIR/scripts/export_epub_to_md.py" "$@"
        ;;

    inbox|batch)
        "$PROJECT_DIR/auto-pipeline.sh" --standalone "$@"
        ;;

    status|info)
        echo "════════════════════════════════════════════════════════════════════"
        echo "  🔍 Trạng thái hệ thống ebook-shortform (Cá nhân)"
        echo "════════════════════════════════════════════════════════════════════"
        echo "• Môi trường Python: $VENV_BIN"
        if command -v agy >/dev/null 2>&1 || [[ -x "$HOME/.local/bin/agy" ]]; then
            echo "• Antigravity CLI:    ✅ Sẵn sàng (mặc định: ${LLM_MODEL:-gemini-4-neon-medium})"
        elif [[ -n "${GEMINI_API_KEY:-}" ]]; then
            echo "• Gemini API Key:     ✅ Đã cấu hình (${GEMINI_API_KEY:0:6}...)"
        elif [[ -n "${GOOGLE_API_KEY:-}" ]]; then
            echo "• Google API Key:     ✅ Đã cấu hình (${GOOGLE_API_KEY:0:6}...)"
        elif [[ -n "${DEEPSEEK_API_KEY:-}" ]]; then
            echo "• DeepSeek API Key:   ✅ Đã cấu hình"
        elif [[ -n "${OPENAI_API_KEY:-}" ]]; then
            echo "• OpenAI API Key:     ✅ Đã cấu hình"
        elif [[ -n "${GOOGLE_CLOUD_PROJECT:-}" ]]; then
            echo "• Vertex AI GCP:      ✅ $GOOGLE_CLOUD_PROJECT"
        else
            echo "• LLM API Key:        ⚠️ Chưa cấu hình Antigravity CLI (agy) hoặc GEMINI_API_KEY trong .env"
        fi

        echo ""
        echo "• Sách chờ xử lý trong inbox/:"
        inbox_count=$(find "$PROJECT_DIR/inbox" -maxdepth 1 -type f \( -name "*.epub" -o -name "*.pdf" \) | wc -l | tr -d ' ')
        echo "  - $inbox_count file(s)"
        if [[ "$inbox_count" -gt 0 ]]; then
            find "$PROJECT_DIR/inbox" -maxdepth 1 -type f \( -name "*.epub" -o -name "*.pdf" \) -exec basename {} \; | sed 's/^/    → /'
        fi

        echo ""
        echo "• Sách đã tóm tắt trong output/:"
        output_count=$(find "$PROJECT_DIR/output" -maxdepth 1 -type f -name "*_short.epub" | wc -l | tr -d ' ')
        echo "  - $output_count bản tóm tắt Shortform"
        if [[ "$output_count" -gt 0 ]]; then
            find "$PROJECT_DIR/output" -maxdepth 1 -type f -name "*_short.epub" -exec basename {} \; | sed 's/^/    → /'
        fi

        echo ""
        echo "• Podcast đã tạo trong output/podcasts/:"
        pod_count=$(find "$PROJECT_DIR/output/podcasts" -maxdepth 1 -type f -name "*.mp3" 2>/dev/null | wc -l | tr -d ' ' || echo "0")
        echo "  - $pod_count podcast MP3"
        echo "════════════════════════════════════════════════════════════════════"
        ;;

    help|--help|-h|*)
        usage
        ;;
esac
