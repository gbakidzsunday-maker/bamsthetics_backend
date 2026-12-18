# Bamsthetics.ng API image.
#
#   docker build -t bamsthetics-api .                          # runtime image (the LAST stage is the default)
#   docker build --target test -t bamsthetics-api:test .       # test image (needs a Postgres, see docker-compose.yml)
#
# The runtime stage must stay last: platforms such as Render build the final stage when no
# target is given, so the final stage is what gets deployed.
#
# BASE can be overridden for offline builds, e.g. --build-arg BASE=<local image with python 3.12>.
ARG BASE=python:3.12-slim

# ---------- base: dependencies and code, shared by the test and runtime stages ----------
FROM ${BASE} AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PORT=8000

WORKDIR /app

# Unprivileged user. The API only needs read access to the code.
RUN groupadd --system app && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app

# Dependencies go in a virtual environment: it works the same on the official Python image
# and on distributions that block system-wide pip installs.
RUN python3 -m venv /opt/venv

# Dependencies first, so code changes do not reinstall packages.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY migrations ./migrations
COPY apps_script ./apps_script

# ---------- test image: adds the test suite and dev tools ----------
FROM base AS test

USER root
COPY requirements-dev.txt pytest.ini ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY tests ./tests
USER app

ENV APP_ENV=test
CMD ["python", "-m", "pytest", "-p", "no:warnings", "-p", "no:cacheprovider", "-rs"]

# ---------- runtime image: KEEP THIS LAST so it is the default build target ----------
FROM base AS runtime

USER app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000') + '/health', timeout=4)"

# --proxy-headers / --forwarded-allow-ips: the app sits behind a proxy (Render, Docker
# networks), so the client IP comes from X-Forwarded-For. Without this, the login rate
# limit would count every visitor as the proxy. Only use this when the proxy is the
# only way in to the container.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
