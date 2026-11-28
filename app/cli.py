from __future__ import annotations

import argparse
import getpass
import sys

from .config import get_settings
from .crypto import decrypt, encrypt_with_keys, hash_password
from .db import SessionLocal
from .models import Camera, Destination, Setting


def _hash_password() -> None:
    parser = argparse.ArgumentParser(prog="hash-password")
    parser.add_argument("password", nargs="?")
    args = parser.parse_args()
    password = args.password or getpass.getpass("Password: ")
    print(hash_password(password))


def _rotate_key() -> None:
    parser = argparse.ArgumentParser(prog="rotate-key")
    parser.add_argument("--new-key", required=True)
    args = parser.parse_args()
    settings = get_settings()
    new_key = args.new_key
    if len(new_key) < 16:
        raise SystemExit("The new key must be at least 16 characters.")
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
