from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

from .config import get_settings
from .db import backup_sqlite


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a consistent SQLite backup")
    parser.add_argument(
        "--output",
        help="target file (default: data/backups/manual-<timestamp>.sqlite3)",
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


if __name__ == "__main__":
    main()
