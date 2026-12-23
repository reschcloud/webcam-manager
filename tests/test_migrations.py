# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""Migrations of a database that contains data, and the rotation of the secret key."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from app import db as database
from app.config import get_settings

BEFORE_PARAMETER_SETS = "c4f1a9d2e7b8"


def _reset() -> None:
    with database.engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        for name in inspect(connection).get_table_names():
            connection.exec_driver_sql(f'DROP TABLE "{name}"')
        connection.commit()
    database.engine.dispose()


@pytest.fixture()
def empty_database():
    backups = get_settings().backup_dir
    shutil.rmtree(backups, ignore_errors=True)
    _reset()
    yield backups
    _reset()
    shutil.rmtree(backups, ignore_errors=True)


def _upgrade(revision: str) -> None:
    config = Config()
    config.set_main_option("script_location", str(database.MIGRATIONS_DIR))
    command.upgrade(config, revision)


def _insert(connection, table: str, **values) -> None:
    """Insert a row; columns without a default get a value that fits their type."""
    for column in inspect(connection).get_columns(table):
        if column["name"] in values or column["nullable"] or column["default"] is not None:
            continue
        if column["primary_key"]:
            continue
        kind = str(column["type"]).upper()
        if "CHAR" in kind or "TEXT" in kind:
            values[column["name"]] = "x"
        elif "DATE" in kind:
            values[column["name"]] = "2026-12-01 10:00:00.000000"
        else:
            values[column["name"]] = 1
    names = ", ".join(values)
    marks = ", ".join(f":{name}" for name in values)
    connection.execute(text(f"INSERT INTO {table} ({names}) VALUES ({marks})"), values)


def _old_installation() -> None:
    _upgrade(BEFORE_PARAMETER_SETS)
    with database.engine.begin() as connection:
        _insert(connection, "cameras", id=1, name="Garden", interval_seconds=900)
        _insert(connection, "destinations", id=1, name="Server", protocol="ftps")
        _insert(connection, "camera_destinations", camera_id=1, destination_id=1)
        _insert(connection, "snapshots", id=1, camera_id=1)
        _insert(connection, "events", id=1, camera_id=1, kind="camera_offline", message="down")


def test_data_of_an_old_installation_is_kept(empty_database):
    _old_installation()
    database.run_migrations()
    with database.SessionLocal() as session:
        from app.models import Camera, CameraDestination, Destination, Event, Snapshot

        camera = session.get(Camera, 1)
        assert camera is not None and camera.name == "Garden"
        assert [variant.interval_seconds for variant in camera.variants] == [900]
        snapshot = session.get(Snapshot, 1)
        assert snapshot is not None and snapshot.variant_id == camera.variants[0].id
        assert session.get(Destination, 1) is not None
        assert session.get(CameraDestination, (1, 1)) is not None
        event = session.get(Event, 1)
        assert event is not None and event.message == "down"
        assert session.execute(text("PRAGMA foreign_key_check")).all() == []
    assert len(list(empty_database.glob("pre-migration-*.sqlite3"))) == 1


def test_failed_migration_leaves_the_database_unchanged(empty_database, tmp_path, monkeypatch):
    _old_installation()
    copy = tmp_path / "migrations"
    shutil.copytree(database.MIGRATIONS_DIR, copy, ignore=shutil.ignore_patterns("__pycache__"))
    (copy / "versions" / "zz_broken.py").write_text(
        "from alembic import op\n"
        "import sqlalchemy as sa\n"
        "revision = 'broken'\n"
        "down_revision = 'd8e2b6c4a1f9'\n"
        "def upgrade():\n"
        "    op.create_table('half_done', sa.Column('id', sa.Integer()))\n"
        "    raise RuntimeError('stop')\n"
    )
    # The broken revision replaces everything after the parameter sets.
    for name in _files_after("d8e2b6c4a1f9"):
        (copy / "versions" / name).unlink()
    older = empty_database / "pre-migration-20260101-000000.sqlite3"
    empty_database.mkdir(parents=True, exist_ok=True)
    older.write_bytes(b"older backup")

    with monkeypatch.context() as patch:
        patch.setattr(database, "MIGRATIONS_DIR", copy)
        with pytest.raises(RuntimeError, match="stop"):
            database.run_migrations()

    with database.engine.connect() as connection:
        tables = inspect(connection).get_table_names()
        revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
        cameras = connection.execute(text("SELECT count(*) FROM cameras")).scalar()
    assert "half_done" not in tables and "camera_variants" not in tables
    assert revision == BEFORE_PARAMETER_SETS
    assert cameras == 1
    # Restarts do not fill the disk with copies, and the older backup stays.
    assert list(empty_database.glob("pre-migration-*")) == [older]

    database.run_migrations()
    with database.engine.connect() as connection:
        assert "camera_variants" in inspect(connection).get_table_names()


def _files_after(start: str) -> list[str]:
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option("script_location", str(database.MIGRATIONS_DIR))
    script = ScriptDirectory.from_config(config)
    return [Path(item.path).name for item in script.iterate_revisions("head", start)]


def test_rotate_key_encrypts_all_secrets_again(db, monkeypatch, capsys):
    import sys

    from app import appsettings, cli
    from app.crypto import decrypt_with_keys, encrypt
    from app.models import Camera, Destination

    settings = get_settings()
    camera = Camera(name="Garden", url="http://camera.example.test/a.jpg")
    camera.password_enc = encrypt(settings, "camera-password")
    camera.token_enc = encrypt(settings, "camera-token")
    destination = Destination(name="Server", protocol="sftp", host="files.example.test")
    destination.password_enc = encrypt(settings, "server-password")
    destination.private_key_enc = encrypt(settings, "server-key")
    destination.key_passphrase_enc = encrypt(settings, "server-passphrase")
    db.add_all([camera, destination])
    appsettings.set_setting(db, "smtp_password_enc", encrypt(settings, "mail-password") or "")
    appsettings.set_setting(db, "telegram_bot_token_enc", encrypt(settings, "bot-token") or "")
    db.commit()

    new_key = "n" * 40
    monkeypatch.setenv("WCM_NEW_SECRET_KEY", new_key)
    monkeypatch.setattr(sys, "argv", ["app.cli", "rotate-key"])
    cli.main()

    db.expire_all()
    stored = [
        camera.password_enc,
        camera.token_enc,
        destination.password_enc,
        destination.private_key_enc,
        destination.key_passphrase_enc,
        appsettings.get_setting(db, "smtp_password_enc"),
        appsettings.get_setting(db, "telegram_bot_token_enc"),
    ]
    assert [decrypt_with_keys(new_key, value) for value in stored] == [
        "camera-password",
        "camera-token",
        "server-password",
        "server-key",
        "server-passphrase",
        "mail-password",
        "bot-token",
    ]
    assert new_key not in capsys.readouterr().out
