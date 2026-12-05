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

AICOWORKER_LLM_API_KEY=""
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
export LLM_PROVIDER="antigravity"
export LLM_MODEL="gemini-4-neon-medium"
unset AICOWORKER_LLM_API_KEY AICOWORKER_LLM_BASE_URL AICOWORKER_LLM_FALLBACK_MODELS

cd "$PROJECT_DIR"
exec "$PYTHON" -u "$BOT_SCRIPT"
