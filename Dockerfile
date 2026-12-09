# AutoApply in a container: Python, Playwright's Chromium (on a virtual screen), and Tectonic, all included.
# Use with docker compose (see docker-compose.yml and the README).
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    AUTOAPPLY_DATA_DIR=/data \
    AUTOAPPLY_IN_DOCKER=1 \
    AUTOAPPLY_BROWSER=chromium \
    TECTONIC_CACHE_DIR=/data/.tectonic-cache \
    DISPLAY=:99

WORKDIR /app

# Xvfb: a virtual screen, because sites block headless browsers. Fonts so pages and emoji render.
RUN apt-get update \
 && apt-get install -y --no-install-recommends xvfb curl ca-certificates fontconfig \
      fonts-liberation fonts-noto-color-emoji fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install -r requirements.txt \
 && python -m playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/*

# Tectonic (LaTeX compiler for one-page CV PDFs); it fetches LaTeX packages on first use, cached in /data.
RUN cd /usr/local/bin \
 && curl --proto '=https' --tlsv1.2 -fsSL https://drop-sh.fullyjustified.net | sh \
 && tectonic --version

COPY app ./app
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

VOLUME /data
EXPOSE 8000 8090
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD curl -fs http://localhost:8000/api/profile >/dev/null || exit 1
ENTRYPOINT ["docker-entrypoint.sh"]
