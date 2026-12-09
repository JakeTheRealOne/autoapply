#!/usr/bin/env bash
# AutoApply: set up (first run) and start, on macOS and Linux.
#   ./start.sh              set up what's missing, start the app and open it in your browser
#   PORT=8080 ./start.sh    use another port
#   NO_BROWSER=1 ./start.sh don't open a browser tab
set -euo pipefail
cd "$(dirname "$0")"

PORT="${PORT:-8000}"
URL="http://localhost:${PORT}"
bold() { printf '\033[1m%s\033[0m\n' "$*"; }
warn() { printf '\033[33m! %s\033[0m\n' "$*"; }
fail() { printf '\033[31mx %s\033[0m\n' "$*"; exit 1; }

# 1. Python 3.10+
PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    PY="$c"; break
  fi
done
[ -n "$PY" ] || fail "Python 3.10 or newer is needed: https://www.python.org/downloads/"

# 2. Virtual environment with the dependencies (reinstalled when requirements.txt changes)
if [ ! -x .venv/bin/python ] || ! .venv/bin/python -c 'pass' 2>/dev/null; then
  bold "Creating a virtual environment in .venv ..."
  rm -rf .venv
  "$PY" -m venv .venv || fail "Could not create .venv (on Debian/Ubuntu: sudo apt install python3-venv)."
fi
VPY=.venv/bin/python
REQ_HASH="$("$VPY" -c 'import hashlib; print(hashlib.sha256(open("requirements.txt","rb").read()).hexdigest())')"
if [ "$(cat .venv/.requirements 2>/dev/null || true)" != "$REQ_HASH" ]; then
  bold "Installing dependencies ..."
  "$VPY" -m pip install --upgrade pip --quiet
  "$VPY" -m pip install -r requirements.txt --quiet
  echo "$REQ_HASH" > .venv/.requirements
fi

# 3. Gemini API key in .env
[ -f .env ] || cp .env.example .env
if ! grep -Eq '^GOOGLE_AI_KEY=.+' .env; then
  if [ -t 0 ]; then
    bold "AutoApply needs a Gemini API key (free): https://aistudio.google.com/apikey"
    read -r -p "Paste your key (or press Enter to skip for now): " KEY
    if [ -n "$KEY" ]; then
      "$VPY" - "$KEY" <<'EOF'
import re, sys
text = open(".env", encoding="utf-8").read()
line = "GOOGLE_AI_KEY=" + sys.argv[1].strip()
text = re.sub(r"(?m)^GOOGLE_AI_KEY=.*$", lambda _: line, text) if re.search(r"(?m)^GOOGLE_AI_KEY=", text) else text + "\n" + line + "\n"
open(".env", "w", encoding="utf-8").write(text)
EOF
    fi
  fi
  grep -Eq '^GOOGLE_AI_KEY=.+' .env || warn "No GOOGLE_AI_KEY in .env yet: search, scoring, tailoring and filling won't work until you add it."
fi

# 4. A browser for applying: Google Chrome, or Playwright's Chromium
has_chrome() {
  [ -d "/Applications/Google Chrome.app" ] || [ -d "$HOME/Applications/Google Chrome.app" ] ||
    command -v google-chrome >/dev/null 2>&1 || command -v google-chrome-stable >/dev/null 2>&1
}
if ! has_chrome && [ ! -f .venv/.chromium ]; then
  bold "Google Chrome not found: installing Playwright's Chromium instead ..."
  if "$VPY" -m playwright install chromium; then
    touch .venv/.chromium
  else
    warn "Could not install Chromium. Install Google Chrome to use Apply (on Linux: python -m playwright install-deps chromium)."
  fi
fi

# 5. Tectonic, the LaTeX compiler for tailored PDFs
if ! command -v tectonic >/dev/null 2>&1 && [ ! -x .tools/tectonic ] && [ ! -f .tools/.skip ]; then
  if [ -t 0 ]; then
    read -r -p "Install Tectonic (LaTeX compiler, ~30 MB) into .tools/ for CV PDFs? [Y/n] " ANSWER
  else
    ANSWER=n
  fi
  if [[ ! "${ANSWER:-y}" =~ ^[Nn] ]]; then
    mkdir -p .tools
    (cd .tools && curl --proto '=https' --tlsv1.2 -fsSL https://drop-sh.fullyjustified.net | sh) ||
      warn "Tectonic install failed. See https://tectonic-typesetting.github.io/en-US/install.html"
  else
    mkdir -p .tools && touch .tools/.skip
    warn "Skipped Tectonic: tailored CVs can't be compiled to PDF. Delete .tools/.skip to be asked again."
  fi
fi

# 6. Start
bold "Starting AutoApply at ${URL}  (Ctrl+C to stop)"
if [ -z "${NO_BROWSER:-}" ]; then
  ( sleep 2
    if [ "$(uname)" = Darwin ]; then open "$URL"
    elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL" >/dev/null 2>&1
    fi ) &
fi
exec "$VPY" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT"
