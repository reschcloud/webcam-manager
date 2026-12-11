# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.crypto import (
    decrypt_with_keys,
    encrypt_with_keys,
    hash_password,
    session_secret,
    verify_password,
)


def test_encrypt_decrypt_roundtrip():
    token = encrypt_with_keys("key-one", "s3cret")
    assert token is not None
    assert "s3cret" not in token
    assert decrypt_with_keys("key-one", token) == "s3cret"


def test_previous_key_can_decrypt():
    token = encrypt_with_keys("old-key", "value")
    assert decrypt_with_keys("new-key", token, previous="old-key") == "value"


def test_wrong_key_fails_loudly():
    token = encrypt_with_keys("key-one", "value")
    with pytest.raises(ValueError, match="WCM_SECRET_KEY"):
        decrypt_with_keys("key-two", token)


def test_empty_values():
    assert encrypt_with_keys("key", None) is None
    assert encrypt_with_keys("key", "") is None
    assert decrypt_with_keys("key", None) is None


def test_session_secret_is_deterministic_and_separate():
    first = session_secret("key-one")
    assert first == session_secret("key-one")
    assert first != session_secret("key-two")
    assert first != encrypt_with_keys("key-one", "x")


def test_password_hash_roundtrip():
    encoded = hash_password("correct horse")
    assert encoded.startswith("scrypt$")
    assert verify_password("correct horse", encoded)
    assert not verify_password("wrong", encoded)
    assert not verify_password("correct horse", "not-a-hash")


def test_insecure_defaults_are_reported():
    from app.config import Settings

    insecure = Settings(
        _env_file=None,
        secret_key="short",
        admin_password="admin",
    )
    reasons = insecure.insecure_reasons
    assert any("WCM_SECRET_KEY" in reason for reason in reasons)
    assert any("WCM_ADMIN_PASSWORD" in reason for reason in reasons)

    secure = Settings(
        _env_file=None,
        secret_key="x" * 64,
        admin_password="a-strong-password",
    )
    assert secure.insecure_reasons == []

    empty = Settings(_env_file=None, secret_key="x" * 64, admin_password="")
    assert any("WCM_ADMIN_PASSWORD" in reason for reason in empty.insecure_reasons)

    legacy = Settings(
        _env_file=None,
        secret_key="x" * 64,
        admin_password="",
        admin_password_hash=hash_password("a-strong-password"),
    )
    assert legacy.using_legacy_password_hash
    assert legacy.insecure_reasons == []

    # A weak plain-text password is not rescued by a hash next to it: the plain text applies.
    weak = Settings(
        _env_file=None,
        secret_key="x" * 64,
        admin_password="short",
        admin_password_hash=hash_password("a-strong-password"),
    )
    assert not weak.using_legacy_password_hash
    assert any("WCM_ADMIN_PASSWORD" in reason for reason in weak.insecure_reasons)


def test_settings_helpers():
    settings = SimpleNamespace(secret_key="key-one", secret_key_previous=None)
    from app.crypto import decrypt, encrypt

    token = encrypt(settings, "abc")
    assert decrypt(settings, token) == "abc"
