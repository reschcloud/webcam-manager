# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import argparse
import shutil
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from .config import get_settings
from .db import SessionLocal, backup_sqlite


def backup_payloads(settings, target_dir: Path) -> int:
    """Copy each local image that the database refers to into the backup."""
    from .models import Snapshot
    from .storage import local_file_path

    target_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    with SessionLocal() as db:
        rows = db.scalars(select(Snapshot.local_path).where(Snapshot.local_path.is_not(None))).all()
    for relative in rows:
        if not relative:
            continue
        source = local_file_path(settings, relative)
        if source is None or not source.exists():
            continue
        target = target_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied += 1
    return copied


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a consistent SQLite backup")
    parser.add_argument(
        "--output",
        help="target file (default: data/backups/manual-<timestamp>.sqlite3)",
    )
    parser.add_argument(
        "--with-payloads",
        action="store_true",
        help="also copy local snapshot files referenced by the database",
    )
    args = parser.parse_args()
    settings = get_settings()
    if not settings.db_path.exists():
        raise SystemExit(f"database not found: {settings.db_path}")
    if args.output:
        target = Path(args.output)
        if not target.is_absolute():
            target = settings.data_dir / target
    else:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = settings.backup_dir / f"manual-{stamp}.sqlite3"

    backup_sqlite(settings.db_path, target)
    print(target)
    if args.with_payloads:
        # Each backup has its own image folder. Thus, many backups do not fill a shared folder
        # that nothing cleans.
        payload_dir = target.with_name(f"{target.stem}-payloads")
        count = backup_payloads(settings, payload_dir)
        print(f"{count} payload file(s) copied to {payload_dir}")


if __name__ == "__main__":
    main()
