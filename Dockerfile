# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        openssl \
        util-linux \
        fonts-dejavu-core \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md alembic.ini LICENSE ./
COPY app ./app
RUN pip install . \
    && rm -rf /app/build /app/*.egg-info

COPY scripts ./scripts
RUN chmod +x scripts/*.sh \
    && useradd --uid 1000 --create-home app

EXPOSE 8443

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import os, ssl, urllib.request; port=os.environ.get('WCM_PORT','8443'); mode=os.environ.get('WCM_TLS_MODE','self-signed'); scheme='http' if mode=='off' else 'https'; ctx=ssl.create_default_context(); ctx.check_hostname=False; ctx.verify_mode=ssl.CERT_NONE; urllib.request.urlopen(f'{scheme}://127.0.0.1:{port}/healthz', context=ctx, timeout=5)"]

ENTRYPOINT ["/app/scripts/entrypoint.sh"]
