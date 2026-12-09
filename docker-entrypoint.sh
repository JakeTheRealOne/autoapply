#!/bin/sh
# Start a virtual screen for the browser, then the app.
set -e
rm -f /tmp/.X99-lock
Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp >/dev/null 2>&1 &
# The browser profile may be left locked if the container was killed mid-session.
rm -f /data/browser-docker/SingletonLock /data/browser-docker/SingletonCookie /data/browser-docker/SingletonSocket 2>/dev/null || true
exec python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
