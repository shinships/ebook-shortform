#!/usr/bin/env bash
# =============================================================================
# setup_schedule.sh — Quản lý tự động hóa macOS LaunchAgent (Lịch 12:10 & Telegram Bot)
#
# Cách dùng:
#   ./scripts/setup_schedule.sh status            # Xem trạng thái cả 2 dịch vụ
#   ./scripts/setup_schedule.sh install-all       # Cài đặt cả 2 dịch vụ ngầm
#
#   -- Dịch vụ Lịch chạy 12:10 hàng ngày:
#   ./scripts/setup_schedule.sh schedule-install
#   ./scripts/setup_schedule.sh schedule-uninstall
#   ./scripts/setup_schedule.sh schedule-run
#
#   -- Dịch vụ Telegram Inbound Bot (24/7):
#   ./scripts/setup_schedule.sh bot-install
#   ./scripts/setup_schedule.sh bot-status
#   ./scripts/setup_schedule.sh bot-uninstall
#   ./scripts/setup_schedule.sh bot-logs
#
#   -- Dịch vụ đồng bộ epub sang Apple Books (iCloud):
#   ./scripts/setup_schedule.sh books-install
#   ./scripts/setup_schedule.sh books-status
#   ./scripts/setup_schedule.sh books-run          # copy epub mới ngay bây giờ
#   ./scripts/setup_schedule.sh books-dry-run      # xem trước, không copy
#   ./scripts/setup_schedule.sh books-uninstall
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

# 1. Daily Schedule Service
DAILY_PLIST="com.mktmda.hearo.plist"
DAILY_SRC="$SCRIPT_DIR/$DAILY_PLIST"
DAILY_DEST="$HOME/Library/LaunchAgents/$DAILY_PLIST"

# 2. Telegram Bot Service
BOT_PLIST="com.mktmda.hearo-bot.plist"
BOT_SRC="$SCRIPT_DIR/$BOT_PLIST"
BOT_DEST="$HOME/Library/LaunchAgents/$BOT_PLIST"

# 3. Apple Books Sync Service (copy epub trong output/ vào iCloud Books)
BOOKS_PLIST="com.mktmda.hearo-books-sync.plist"
BOOKS_SRC="$SCRIPT_DIR/$BOOKS_PLIST"
BOOKS_DEST="$HOME/Library/LaunchAgents/$BOOKS_PLIST"

# Legacy plists for clean migration
LEGACY_DAILY_DEST="$HOME/Library/LaunchAgents/com.mktmda.ebook-shortform.plist"
LEGACY_BOT_DEST="$HOME/Library/LaunchAgents/com.mktmda.ebook-telegram-bot.plist"

mkdir -p "$HOME/Library/LaunchAgents" "$PROJECT_DIR/logs"

ACTION="${1:-status}"

install_service() {
    local src="$1"
    local dest="$2"
    local label="$3"

    if launchctl list | grep -q "$label"; then
        launchctl unload "$dest" 2>/dev/null || true
    fi
    cp "$src" "$dest"
    launchctl load "$dest"
}

uninstall_service() {
    local dest="$1"
    local label="$2"
    if [[ -f "$dest" ]]; then
        launchctl unload "$dest" 2>/dev/null || true
        rm -f "$dest"
    fi
}

case "$ACTION" in
    # ── Status chung ──
    status)
        echo "═══════════════════════════════════════════════════════════"
        echo "  📊 TRẠNG THÁI CÁC DỊCH VỤ TỰ ĐỘNG HÓA HEARO (MACOS)"
        echo "═══════════════════════════════════════════════════════════"
        echo ""
        echo "1️⃣  Lịch quét tự động 12:10 hàng ngày (Hearo Daily Pipeline):"
        if launchctl list | grep -qE "com.mktmda.hearo\b|com.mktmda.ebook-shortform\b"; then
            echo "   🟢 Đang HOẠT ĐỘNG (12:10 mỗi ngày)"
        else
            echo "   ⚪ Chưa kích hoạt (Bật bằng: ./scripts/setup_schedule.sh schedule-install)"
        fi
        echo ""
        echo "2️⃣  Hearo Telegram Inbound Bot (Tiếp nhận sách & podcast 24/7):"
        if launchctl list | grep -qE "com.mktmda.hearo-bot\b|com.mktmda.ebook-telegram-bot\b"; then
            echo "   🟢 Đang HOẠT ĐỘNG (Lắng nghe tin nhắn Telegram ngầm)"
        else
            echo "   ⚪ Chưa kích hoạt (Bật bằng: ./scripts/setup_schedule.sh bot-install)"
        fi
        echo ""
        echo "3️⃣  Đồng bộ epub sang Apple Books (iCloud):"
        if launchctl list | grep -q "com.mktmda.hearo-books-sync"; then
            echo "   🟢 Đang HOẠT ĐỘNG (epub mới trong output/ tự vào Books)"
        else
            echo "   ⚪ Chưa kích hoạt (Bật bằng: ./scripts/setup_schedule.sh books-install)"
        fi
        echo ""
        echo "4️⃣  Radar Sách Mới & High-Rating Tuần Này (Amazon, Goodreads):"
        echo "   🌟 Tự động đẩy qua Telegram Bot vào Thứ Hai 09:00 hàng tuần"
        echo "   💡 Kiểm tra nhanh: ./scripts/setup_schedule.sh weekly-dry-run"
        echo "   🚀 Bắn tin ngay:    ./scripts/setup_schedule.sh weekly-run"
        echo ""
        echo "═══════════════════════════════════════════════════════════"
        ;;

    install-all)
        echo "📦 Đang dọn dẹp dịch vụ cũ & cài đặt dịch vụ Hearo mới..."
        uninstall_service "$LEGACY_DAILY_DEST" "com.mktmda.ebook-shortform"
        uninstall_service "$LEGACY_BOT_DEST" "com.mktmda.ebook-telegram-bot"
        install_service "$DAILY_SRC" "$DAILY_DEST" "com.mktmda.hearo"
        install_service "$BOT_SRC" "$BOT_DEST" "com.mktmda.hearo-bot"
        echo "✅ Đã kích hoạt cả Lịch 12:10 và Hearo Telegram Bot thành công!"
        ;;

    # ── Quản lý Lịch 12:10 ──
    install|schedule-install)
        echo "📦 Đang cài đặt Lịch Hearo chạy 12:10 mỗi ngày..."
        uninstall_service "$LEGACY_DAILY_DEST" "com.mktmda.ebook-shortform"
        install_service "$DAILY_SRC" "$DAILY_DEST" "com.mktmda.hearo"
        echo "✅ Đã kích hoạt lịch chạy 12:10 hàng ngày!"
        ;;

    schedule-run|run-now)
        echo "🚀 Kích hoạt chạy pipeline ngay bây giờ qua LaunchAgent..."
        if launchctl list | grep -q "com.mktmda.hearo"; then
            launchctl start com.mktmda.hearo
            echo "✅ Đã gửi tín hiệu! Xem log: tail -f $PROJECT_DIR/logs/launchd.stdout.log"
        elif launchctl list | grep -q "com.mktmda.ebook-shortform"; then
            launchctl start com.mktmda.ebook-shortform
            echo "✅ Đã gửi tín hiệu! Xem log: tail -f $PROJECT_DIR/logs/launchd.stdout.log"
        else
            "$PROJECT_DIR/auto-pipeline.sh"
        fi
        ;;

    uninstall|schedule-uninstall)
        echo "🗑️  Đang hủy lịch chạy 12:10..."
        uninstall_service "$DAILY_DEST" "com.mktmda.hearo"
        uninstall_service "$LEGACY_DAILY_DEST" "com.mktmda.ebook-shortform"
        echo "✅ Đã gỡ bỏ lịch chạy 12:10."
        ;;

    # ── Quản lý Telegram Inbound Bot ──
    bot-install)
        echo "🤖 Đang cài đặt dịch vụ Hearo Telegram Bot 24/7..."
        uninstall_service "$LEGACY_BOT_DEST" "com.mktmda.ebook-telegram-bot"
        install_service "$BOT_SRC" "$BOT_DEST" "com.mktmda.hearo-bot"
        echo "✅ Hearo Telegram Bot đã được nạp vào macOS LaunchAgent!"
        echo "📝 Log bot: $PROJECT_DIR/logs/telegram_bot.stdout.log"
        ;;

    bot-status)
        echo "🤖 Trạng thái Hearo Telegram Bot Daemon:"
        if launchctl list | grep -qE "com.mktmda.hearo-bot|com.mktmda.ebook-telegram-bot"; then
            echo "   🟢 Đang HOẠT ĐỘNG"
            launchctl list | grep -E "com.mktmda.hearo-bot|com.mktmda.ebook-telegram-bot"
        else
            echo "   ⚪ Chưa chạy. Bật bằng: ./scripts/setup_schedule.sh bot-install"
        fi
        ;;

    bot-logs)
        tail -f "$PROJECT_DIR/logs/telegram_bot.stdout.log" "$PROJECT_DIR/logs/telegram_bot.stderr.log"
        ;;

    bot-uninstall)
        echo "🗑️  Đang dừng và gỡ bỏ Telegram Bot..."
        uninstall_service "$BOT_DEST" "com.mktmda.hearo-bot"
        uninstall_service "$LEGACY_BOT_DEST" "com.mktmda.ebook-telegram-bot"
        echo "✅ Đã gỡ bỏ Telegram Bot."
        ;;

    # ── Đồng bộ epub sang Apple Books ──
    books-install)
        echo "📚 Đang cài đặt dịch vụ đồng bộ epub sang Apple Books..."
        install_service "$BOOKS_SRC" "$BOOKS_DEST" "com.mktmda.hearo-books-sync"
        echo "✅ Epub mới trong output/ sẽ tự được copy vào iCloud Books."
        echo "📝 Log: $PROJECT_DIR/logs/books_sync.stdout.log (lỗi: books_sync.stderr.log)"
        ;;

    books-status)
        echo "📚 Trạng thái đồng bộ Apple Books:"
        if launchctl list | grep -q "com.mktmda.hearo-books-sync"; then
            echo "   🟢 Đang HOẠT ĐỘNG"
            launchctl list | grep "com.mktmda.hearo-books-sync"
        else
            echo "   ⚪ Chưa chạy. Bật bằng: ./scripts/setup_schedule.sh books-install"
        fi
        ;;

    books-run)
        "$PROJECT_DIR/.venv-mac/bin/python" "$SCRIPT_DIR/sync_to_apple_books.py"
        ;;

    books-dry-run)
        "$PROJECT_DIR/.venv-mac/bin/python" "$SCRIPT_DIR/sync_to_apple_books.py" --dry-run
        ;;

    books-uninstall)
        echo "🗑️  Đang gỡ dịch vụ đồng bộ Apple Books..."
        uninstall_service "$BOOKS_DEST" "com.mktmda.hearo-books-sync"
        echo "✅ Đã gỡ bỏ dịch vụ đồng bộ Apple Books."
        ;;

    # ── Radar Gợi Ý Sách Tuần ──
    weekly-run)
        echo "🌟 Kích hoạt gửi bản tin Radar Sách Hay Tuần Này tới Telegram..."
        "$PROJECT_DIR/.venv-mac/bin/python" "$SCRIPT_DIR/send_weekly_recommendations.py"
        ;;

    weekly-dry-run)
        echo "🔍 Xem trước nội dung Radar Sách Hay Tuần Này (không gửi)..."
        "$PROJECT_DIR/.venv-mac/bin/python" "$SCRIPT_DIR/send_weekly_recommendations.py" --dry-run
        ;;

    *)
        echo "Lựa chọn không hợp lệ: $ACTION"
        echo "Cách dùng: $0 {status|install-all|schedule-install|schedule-uninstall|bot-install|bot-status|bot-logs|bot-uninstall|books-install|books-status|books-run|books-dry-run|books-uninstall|weekly-run|weekly-dry-run}"
        exit 1
        ;;
esac
