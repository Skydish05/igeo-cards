# API image. Build from the repo root:
#   docker build -t igeo-cards-api .

# --- builder: install dependencies into a self-contained venv ---
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Only the dependency list from pyproject.toml, not the igeo-cards package itself:
# app/config.py locates labels_ko.csv relative to the source tree, which breaks
# once `app` is installed into site-packages. Copying only pyproject.toml also
# means this layer is rebuilt when dependencies change, not on every code edit.
COPY pyproject.toml .
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies']))" > requirements.txt \
    && pip install -r requirements.txt

# --- css: compile app/styles/app.css ---
# Built here, once, instead of by a 130 KB script in every visitor's browser.
# Tailwind's standalone program needs no Node. Both tools are pinned by version
# and checksum, and only the finished app.css leaves this stage.
FROM python:3.12-slim AS css
ADD --checksum=sha256:e47695cee3f0d90623a91f3939b08bdee610eb5ad99340adff9d4145b284d6cc --chmod=755 \
    https://github.com/tailwindlabs/tailwindcss/releases/download/v4.3.5/tailwindcss-linux-x64 /usr/local/bin/tailwindcss
ADD --checksum=sha256:b1e758e7a719ca213ec51b2ebcc58678dd5b79a845b2853cb8a7426b53680762 \
    https://github.com/saadeghi/daisyui/releases/download/v5.8.3/daisyui.mjs /build/styles/
ADD --checksum=sha256:e3dc6a029c5e98dadb1eb108aa7559dfc6dbe35b0334677093ce044f93e3197c \
    https://github.com/saadeghi/daisyui/releases/download/v5.8.3/daisyui-theme.mjs /build/styles/
WORKDIR /build
COPY app/styles ./styles
COPY app/static ./static
COPY app/templates ./templates
RUN tailwindcss --input styles/app.css --output /out/app.css --minify

# For local development: `docker build --target css-out --output app/static .`
FROM scratch AS css-out
COPY --from=css /out/app.css /

# --- runtime: no pip cache or build leftovers, non-root ---
FROM python:3.12-slim

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# A fixed UID so file ownership is predictable on mounted volumes.
RUN useradd --create-home --uid 10001 app
WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
# Explicit paths instead of `COPY . .`, so nothing unexpected (a stray .env,
# eval photos) can end up in the image even if .dockerignore misses it.
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
COPY --from=css /out/app.css ./app/static/app.css
# The vocabulary source of truth (CLAUDE.md rule 1); the API reads the Korean
# word, romanization and TOPIK level from it.
COPY model_service/labels_ko.csv ./model_service/labels_ko.csv

USER app
EXPOSE 8000

# The slim image has no curl, so the check uses Python's stdlib.
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]

# Migrate and sync labels_ko.csv into `words` on startup: one API instance, and
# both steps are idempotent, so a fresh database (local, CI, EC2) gets its schema
# and vocabulary with no manual step, and a deploy with a fixed CSV applies it.
# With several replicas this should become a separate one-off step to avoid races.
# `exec` makes uvicorn PID 1 so it receives SIGTERM and shuts down cleanly.
CMD ["sh", "-c", "alembic upgrade head && python -m app.seed_words && exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]
