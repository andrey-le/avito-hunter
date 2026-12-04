# Avito Hunter — multi-architecture image (linux/amd64, linux/arm64).
#
# No --platform is pinned: BuildKit selects the matching base image and
# Playwright downloads the Chromium build for the target architecture.
# The image contains the application, its Python dependencies and Chromium;
# all user data lives in the /data volume.

FROM python:3.12-slim-bookworm

ARG TARGETARCH

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    AVITO_DATA_DIR=/data

# tini reaps the collector subprocess and forwards SIGTERM to uvicorn.
# libatomic1 is required by Chromium on arm64; Playwright's --with-deps also
# installs it, but keeping it explicit documents the native dependency.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tini libatomic1 \
    && rm -rf /var/lib/apt/lists/*

# Fail early on architectures the project does not support.
RUN case "${TARGETARCH:-$(dpkg --print-architecture)}" in \
        amd64|arm64) ;; \
        *) echo "Unsupported architecture: ${TARGETARCH:-unknown}" >&2; exit 1 ;; \
    esac

WORKDIR /app

COPY requirements.txt ./
RUN python -m pip install --upgrade pip \
    && python -m pip install -r requirements.txt

# Install the Chromium revision that belongs to the installed Playwright
# package, together with its system libraries.  The browser and the Python
# package therefore always come from the same Playwright release.
RUN python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

COPY . .
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod 0755 /usr/local/bin/docker-entrypoint.sh

# Run as an unprivileged user; /data is the only writable application path.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app \
    && mkdir -p /data \
    && chown -R app:app /data /app /ms-playwright

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/docker-entrypoint.sh"]
