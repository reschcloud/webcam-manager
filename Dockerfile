# syntax=docker/dockerfile:1
# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2
# Pinned by digest; Dependabot proposes updates (see .github/dependabot.yml).
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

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

# Runtime dependencies come from a hash-pinned lock file; the app itself is
# installed without resolving anything else.
COPY requirements.lock ./
RUN pip install --require-hashes --no-deps -r requirements.lock

COPY pyproject.toml README.md alembic.ini LICENSE THIRD_PARTY_NOTICES.md ./
COPY LICENSES ./LICENSES
COPY app ./app
# Release builds pass VERSION=X.Y.Z (the same as in the code); compose.dev.yaml passes "dev",
# so a local build never asks GitHub for updates.
ARG VERSION=""
RUN if [ -n "$VERSION" ]; then \
        sed -i "s/^__version__ = .*/__version__ = \"$VERSION\"/" app/__init__.py; \
    fi \
    && pip install --no-deps . \
    && rm -rf /app/build /app/*.egg-info

COPY scripts ./scripts
RUN chmod +x scripts/*.sh \
    && useradd --uid 1000 --create-home app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
    CMD ["python", "-m", "app.healthcheck"]

ENTRYPOINT ["/app/scripts/entrypoint.sh"]
