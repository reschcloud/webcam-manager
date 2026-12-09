# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import os
import tempfile

_TMP = tempfile.mkdtemp(prefix="wcm-tests-")
os.environ["WCM_DATA_DIR"] = _TMP
os.environ["WCM_SECRET_KEY"] = "test-secret-key-0123456789"
os.environ["WCM_SECRET_KEY_PREVIOUS"] = ""
os.environ["WCM_ADMIN_PASSWORD"] = "admin"
os.environ["WCM_ADMIN_PASSWORD_HASH"] = ""
os.environ["WCM_COOKIE_SECURE"] = "false"
os.environ["WCM_SCHEDULER_ENABLED"] = "false"
os.environ["WCM_UPDATE_CHECK"] = "false"
os.environ["WCM_TLS"] = "off"
os.environ["WCM_TZ"] = "UTC"
os.environ["WCM_LOG_LEVEL"] = "WARNING"
os.environ["WCM_ALLOW_INSECURE_DEFAULTS"] = "true"

import pytest  # noqa: E402


@pytest.fixture()
def db():
    from sqlalchemy import text

    from app.db import Base, SessionLocal, engine

    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS alembic_version"))
    Base.metadata.create_all(engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS alembic_version"))
