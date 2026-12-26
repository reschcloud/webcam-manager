# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""Sign-in with passkeys (WebAuthn, ADR 0046). WCM_ADMIN_PASSWORD always works as well."""

from __future__ import annotations

import ipaddress
import json
import logging
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import urlsplit

import webauthn
from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from .db import SessionLocal
from .i18n import t
from .models import Passkey
from .util import utcnow

log = logging.getLogger(__name__)

# One fixed value for the one admin: a second passkey on the same device replaces the first.
USER_HANDLE = b"webcam-manager"
CHALLENGE_SECONDS = 300
MAX_CHALLENGES = 1000


@dataclass(frozen=True)
class Challenge:
    purpose: str  # "register" | "login"
    origin: str
    rp_id: str
    expires: float


class ChallengeStore:
    """Open requests in memory (one process): each is valid once and for 5 minutes at most."""

    def __init__(self) -> None:
        self._items: OrderedDict[bytes, Challenge] = OrderedDict()
        self._lock = threading.Lock()

    def create(self, purpose: str, origin: str, rp_id: str) -> bytes:
        value = secrets.token_bytes(32)
        expires = time.monotonic() + CHALLENGE_SECONDS
        with self._lock:
            while len(self._items) >= MAX_CHALLENGES:
                self._items.popitem(last=False)
            self._items[value] = Challenge(purpose, origin, rp_id, expires)
        return value

    def take(self, value: bytes, purpose: str) -> Challenge | None:
        with self._lock:
            item = self._items.pop(value, None)
        if item is None or item.purpose != purpose or item.expires < time.monotonic():
            return None
        return item


challenges = ChallengeStore()


def origin_of(request: Request) -> tuple[str, str]:
    """Origin and domain of the open page.

    The browser itself sets the Origin header on every POST; unlike Host, no reverse proxy
    changes it.
    """
    origin = request.headers.get("origin", "")
    try:
        parts = urlsplit(origin)
        scheme, host = parts.scheme, parts.hostname or ""
    except ValueError:
        scheme, host = "", ""
    if not host or not (scheme == "https" or (scheme == "http" and host == "localhost")):
        raise HTTPException(400, t("Passkeys work only over HTTPS with a valid certificate."))
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return origin, host
    raise HTTPException(400, t("Passkeys work only with a domain name, not with an IP address."))


def _take_challenge(credential: dict, purpose: str) -> tuple[bytes, Challenge]:
    try:
        client_data = json.loads(base64url_to_bytes(credential["response"]["clientDataJSON"]))
        value = base64url_to_bytes(client_data["challenge"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, t("The answer of the passkey is not valid.")) from None
    item = challenges.take(value, purpose)
    if item is None:
        raise HTTPException(400, t("The passkey request is expired. Try again."))
    return value, item


def available_for(db: Session, host: str) -> bool:
    query = select(Passkey.id).where(Passkey.rp_id == host.lower()).limit(1)
    return db.scalar(query) is not None


def exists(credential_id: str) -> bool:
    """For the session check: does the passkey that started this session still exist?"""
    with SessionLocal() as db:
        query = select(Passkey.id).where(Passkey.credential_id == credential_id)
        return db.scalar(query) is not None


def registration_options(db: Session, request: Request) -> dict:
    origin, rp_id = origin_of(request)
    known = db.scalars(select(Passkey.credential_id).where(Passkey.rp_id == rp_id))
    options = webauthn.generate_registration_options(
        rp_id=rp_id,
        rp_name="Webcam Manager",
        user_id=USER_HANDLE,
        user_name="Webcam Manager",
        challenge=challenges.create("register", origin, rp_id),
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[
            PublicKeyCredentialDescriptor(id=base64url_to_bytes(value)) for value in known
        ],
    )
    return json.loads(webauthn.options_to_json(options))


def register(db: Session, name: str, credential: dict) -> Passkey:
    value, challenge = _take_challenge(credential, "register")
    try:
        verified = webauthn.verify_registration_response(
            credential=credential,
            expected_challenge=value,
            expected_rp_id=challenge.rp_id,
            expected_origin=challenge.origin,
            require_user_verification=True,
        )
    except Exception as exc:  # untrusted input: every error means "not valid"
        log.warning("passkey not added: %s", type(exc).__name__)
        raise HTTPException(400, t("The answer of the passkey is not valid.")) from None
    credential_id = bytes_to_base64url(verified.credential_id)
    if db.scalar(select(Passkey.id).where(Passkey.credential_id == credential_id)) is not None:
        raise HTTPException(409, t("This device already has a passkey for Webcam Manager."))
    row = Passkey(
        name=name,
        rp_id=challenge.rp_id,
        credential_id=credential_id,
        public_key=verified.credential_public_key,
        sign_count=verified.sign_count,
    )
    db.add(row)
    db.commit()
    return row


def login_options(request: Request) -> dict:
    origin, rp_id = origin_of(request)
    # No list of passkeys: the device finds its own, and the answer reveals nothing.
    options = webauthn.generate_authentication_options(
        rp_id=rp_id,
        challenge=challenges.create("login", origin, rp_id),
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    return json.loads(webauthn.options_to_json(options))


def authenticate(db: Session, credential: dict) -> Passkey | None:
    """Check the answer of the device: the passkey used, or None if it is unknown or wrong."""
    value, challenge = _take_challenge(credential, "login")
    row = db.scalar(
        select(Passkey).where(
            Passkey.credential_id == str(credential.get("id", "")),
            Passkey.rp_id == challenge.rp_id,
        )
    )
    if row is None:
        return None
    try:
        verified = webauthn.verify_authentication_response(
            credential=credential,
            expected_challenge=value,
            expected_rp_id=challenge.rp_id,
            expected_origin=challenge.origin,
            credential_public_key=row.public_key,
            credential_current_sign_count=row.sign_count,
            require_user_verification=True,
        )
    except Exception as exc:  # see register()
        log.warning("passkey sign-in refused: %s", type(exc).__name__)
        return None
    row.sign_count = verified.new_sign_count
    row.last_used_at = utcnow()
    db.commit()
    return row
