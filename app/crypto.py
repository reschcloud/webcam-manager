# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from typing import TYPE_CHECKING

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

if TYPE_CHECKING:
    from .config import Settings

_SALT = b"webcam-manager-v1"


def derive_key(secret: str, purpose: str, length: int = 32) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=length,
        salt=_SALT,
        info=purpose.encode("ascii"),
    )
    return hkdf.derive(secret.encode("utf-8"))


def session_secret(secret: str) -> str:
    return derive_key(secret, "session-signing").hex()


def password_fingerprint(settings: Settings) -> str:
    """Short keyed tag of the GUI password, stored in each session (ADR 0037).

    A changed WCM_ADMIN_PASSWORD (or legacy hash) changes the tag, so every existing session
    ends at its next request. The keyed HMAC reveals nothing about the password.
    """
    credential = settings.admin_password or settings.admin_password_hash or ""
    key = derive_key(settings.secret_key, "password-fingerprint")
    return hmac.new(key, credential.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def _fernet(secret: str) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(derive_key(secret, "secret-encryption")))


def encrypt_with_keys(secret: str, value: str | None, previous: str | None = None) -> str | None:
    if not value:
        return None
    return _fernet(secret).encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_with_keys(secret: str, token: str | None, previous: str | None = None) -> str | None:
    if not token:
        return None
    fernets = [_fernet(secret)]
    if previous:
        fernets.append(_fernet(previous))
    try:
        return MultiFernet(fernets).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise ValueError(
            "cannot decrypt a stored secret; WCM_SECRET_KEY is wrong or was changed "
            "(set WCM_SECRET_KEY_PREVIOUS for rotation)"
        ) from exc


def encrypt(settings: Settings, value: str | None) -> str | None:
    return encrypt_with_keys(settings.secret_key, value, settings.secret_key_previous)


def decrypt(settings: Settings, token: str | None) -> str | None:
    return decrypt_with_keys(settings.secret_key, token, settings.secret_key_previous)


def hash_password(password: str, salt: bytes | None = None) -> str:
    """scrypt password hash in a self-describing format."""
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$16384$8$1${}${}".format(
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, digest_b64 = encoded.split("$", 5)
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    import hmac

    return hmac.compare_digest(actual, expected)
