# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import argparse
import getpass
import os
import sys

from .crypto import decrypt, encrypt_with_keys, hash_password

# The database modules are imported only by the commands that need them: hash-password
# runs in a throwaway container without data/ (setup.sh) and must not create files there.


def _hash_password() -> None:
    parser = argparse.ArgumentParser(prog="hash-password")
    parser.add_argument("password", nargs="?")
    parser.add_argument(
        "--stdin", action="store_true", help="read the password from the first line of stdin"
    )
    args = parser.parse_args()
    if args.stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = args.password or getpass.getpass("Password: ")
    if not password:
        raise SystemExit("error: empty password")
    print(hash_password(password))


MIN_KEY_LENGTH = 32


def _read_new_key(args) -> str:
    """Read the key from stdin, the environment or a prompt. A key on the command line is visible in
    ps and in the shell history.
    """
    if args.new_key:
        print(
            "warning: --new-key is visible in the process list and shell history; "
            "prefer WCM_NEW_SECRET_KEY, --stdin or the prompt.",
            file=sys.stderr,
        )
        return args.new_key
    if args.stdin:
        return sys.stdin.readline().strip()
    from_env = os.environ.get("WCM_NEW_SECRET_KEY", "")
    if from_env:
        return from_env
    first = getpass.getpass("New secret key: ")
    if getpass.getpass("Repeat the new secret key: ") != first:
        raise SystemExit("The keys do not match.")
    return first


def _rotate_key() -> None:
    parser = argparse.ArgumentParser(prog="rotate-key")
    parser.add_argument("--new-key", help="discouraged: visible in the process list")
    parser.add_argument("--stdin", action="store_true", help="read the new key from stdin")
    args = parser.parse_args()
    from .config import get_settings
    from .db import SessionLocal
    from .models import Camera, Destination, Setting

    settings = get_settings()
    new_key = _read_new_key(args)
    # The same rule as at startup: the app does not start with a shorter key.
    if len(new_key) < MIN_KEY_LENGTH:
        raise SystemExit(f"The new key must be at least {MIN_KEY_LENGTH} characters.")
    with SessionLocal() as db:
        for camera in db.query(Camera).all():
            for field in ("password_enc", "token_enc"):
                value = getattr(camera, field)
                if value:
                    plain = decrypt(settings, value)
                    setattr(camera, field, encrypt_with_keys(new_key, plain))
        for destination in db.query(Destination).all():
            for field in ("password_enc", "private_key_enc", "key_passphrase_enc"):
                value = getattr(destination, field)
                if value:
                    plain = decrypt(settings, value)
                    setattr(destination, field, encrypt_with_keys(new_key, plain))
        for key in ("smtp_password_enc", "telegram_bot_token_enc"):
            row = db.get(Setting, key)
            if row and row.value:
                plain = decrypt(settings, row.value)
                row.value = encrypt_with_keys(new_key, plain) or ""
        db.commit()
    print("Secrets re-encrypted.")
    print("Set WCM_SECRET_KEY to the new key and remove WCM_SECRET_KEY_PREVIOUS.")
    print("Restart the container afterwards.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    parser.add_argument("command", choices=["hash-password", "rotate-key"])
    args, rest = parser.parse_known_args()
    sys.argv = [f"app.cli {args.command}", *rest]
    if args.command == "hash-password":
        _hash_password()
    else:
        _rotate_key()


if __name__ == "__main__":
    main()
