# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import Settings, get_settings

log = logging.getLogger(__name__)

_settings = get_settings()

engine = create_engine(
    _settings.database_url,
    connect_args={"check_same_thread": False, "timeout": 30},
    pool_pre_ping=True,
)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    # After a checkpoint, make the WAL file small again. Do not keep its maximum size.
    cursor.execute("PRAGMA journal_size_limit=67108864")
    cursor.close()


SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


class Base(DeclarativeBase):
    pass


def compact_wal() -> None:
    """Move the WAL into the database and make the WAL empty (daily, after the cleanup)."""
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.exec_driver_sql("PRAGMA optimize")


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def backup_sqlite(source: Path, destination: Path) -> Path:
    """Make a consistent backup while the database is in use. Use the SQLite backup API (safe with
    WAL).
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=30)
    try:
        dst = sqlite3.connect(destination, timeout=30)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return destination


def _prune_old_backups(directory: Path, keep: int = 3) -> None:
    files = sorted(directory.glob("pre-migration-*.sqlite3"), reverse=True)
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            log.warning("could not remove old backup %s", old)


MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def run_migrations(settings: Settings | None = None) -> None:
    from alembic import command
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.script import ScriptDirectory

    settings = settings or _settings
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", settings.database_url)

    script = ScriptDirectory.from_config(cfg)
    head = script.get_current_head()
    with engine.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()

    if current == head:
        return

    target: Path | None = None
    if current is not None and settings.db_path.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = settings.backup_dir / f"pre-migration-{stamp}.sqlite3"
        try:
            backup_sqlite(settings.db_path, target)
            log.info("pre-migration backup written to %s", target)
        except Exception:
            log.exception("pre-migration backup failed; aborting migration")
            raise

    log.info("running database migrations (%s -> %s)", current or "empty", head)
    try:
        command.upgrade(cfg, "head")
    except Exception:
        # All migrations run in one transaction (migrations/env.py): the database is unchanged.
        # Remove the new backup. Otherwise each restart would add one, and the disk fills.
        log.exception("the migration failed; the database is unchanged")
        if target is not None:
            target.unlink(missing_ok=True)
        raise
    _prune_old_backups(settings.backup_dir)
