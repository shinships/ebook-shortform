#!/bin/zsh
set -euo pipefail

if [[ -d "/Users/mktmda/Projects/hearo" ]]; then
  PROJECT_DIR="/Users/mktmda/Projects/hearo"
else
  PROJECT_DIR="/Users/mktmda/Projects/ebook-shortform"
fi

if [[ -x "$PROJECT_DIR/.venv-mac/bin/python" ]]; then
  PYTHON="$PROJECT_DIR/.venv-mac/bin/python"
else
  PYTHON="$PROJECT_DIR/.venv/bin/python"
fi
BOT_SCRIPT="$PROJECT_DIR/scripts/telegram_inbound_bot.py"

AICOWORKER_LLM_API_KEY="$(/usr/bin/security find-generic-password -a hearo -s aicoworker-llm-proxy -w 2>/dev/null || \
  /usr/bin/security find-generic-password -a ebook-shortform -s aicoworker-llm-proxy -w 2>/dev/null || true)"

if [[ -z "$AICOWORKER_LLM_API_KEY" ]]; then
  print -u2 "Missing AICoworker LLM Proxy key in macOS Keychain"
  exit 78
fi

export AICOWORKER_LLM_API_KEY
export LLM_PROVIDER="aicoworker"
export LLM_MODEL="gemini-3.8-flash-tiered"
export AICOWORKER_LLM_BASE_URL="http://127.0.0.1:23334/v1"
unset AICOWORKER_LLM_FALLBACK_MODELS

cd "$PROJECT_DIR"
exec "$PYTHON" -u "$BOT_SCRIPT"
