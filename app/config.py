# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import ipaddress
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Every value comes from a WCM_* environment variable."""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="WCM_", extra="ignore")

    data_dir: Path = Path("/data")
    secret_key: str = "insecure-change-me"
    secret_key_previous: str | None = None
    # The GUI password, in plain text, read on every start (ADR 0037). Up to 0.7 setup.sh
    # stored only a scrypt hash: WCM_ADMIN_PASSWORD_HASH is still accepted while
    # WCM_ADMIN_PASSWORD is empty, so those installations keep working until switched.
    admin_user: str = "admin"
    admin_password: str = "admin"
    admin_password_hash: str | None = None

    host: str = "0.0.0.0"
    # The port inside the container is fixed (project standard): compose publishes
    # WCM_PORT on the host to it. WCM_LISTEN_PORT exists for runs outside a container.
    listen_port: int = 8000
    # WCM_TLS; WCM_TLS_MODE is the name used up to 0.6 and still accepted.
    tls_mode: Literal["self-signed", "custom", "off"] = Field(
        default="self-signed", validation_alias=AliasChoices("WCM_TLS", "WCM_TLS_MODE")
    )
    ssl_certfile: Path | None = None
    ssl_keyfile: Path | None = None
    known_hosts: Path | None = None
    tz: str = "UTC"
    root_path: str = ""
    cookie_secure: bool = True
    session_max_age: int = 12 * 3600
    remember_max_age: int = 30 * 24 * 3600

    trusted_proxies: str = ""
    max_fetch_concurrency: int = 8
    max_upload_concurrency: int = 4
    max_image_concurrency: int = 4
    max_download_bytes: int = 25 * 1024 * 1024
    claim_timeout_seconds: int = 1800
    session_version: str = "1"
    allow_insecure_defaults: bool = False
    log_level: str = "INFO"
    scheduler_enabled: bool = True
    update_check: bool = True

    @field_validator(
        "ssl_certfile", "ssl_keyfile", "known_hosts", "secret_key_previous", mode="before"
    )
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        if value is None or value == "":
            return None
        return value

    @field_validator("tz")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo

        try:
            ZoneInfo(value)
        except Exception as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value

    @field_validator("admin_user")
    @classmethod
    def _valid_admin_user(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("WCM_ADMIN_USER must not be empty")
        if len(value) > 128 or any(ord(char) < 32 for char in value):
            raise ValueError("WCM_ADMIN_USER contains invalid characters")
        return value

    @field_validator("root_path")
    @classmethod
    def _normalize_root_path(cls, value: str) -> str:
        value = value.strip()
        if not value or value == "/":
            return ""
        return "/" + value.strip("/")

    @model_validator(mode="after")
    def _custom_tls_has_paths(self) -> Settings:
        if self.tls_mode == "custom" and (not self.ssl_certfile or not self.ssl_keyfile):
            raise ValueError("WCM_TLS=custom requires WCM_SSL_CERTFILE and WCM_SSL_KEYFILE")
        return self

    @property
    def snapshot_dir(self) -> Path:
        return self.data_dir / "snapshots"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def fallback_dir(self) -> Path:
        return self.data_dir / "fallback"

    @property
    def preview_dir(self) -> Path:
        return self.data_dir / "preview"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "webcam-manager.sqlite3"

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.db_path}"

    @property
    def zone(self):
        from zoneinfo import ZoneInfo

        return ZoneInfo(self.tz)

    @property
    def trusted_networks(self) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for raw in self.trusted_proxies.replace(";", ",").split(","):
            raw = raw.strip()
            if not raw:
                continue
            try:
                networks.append(ipaddress.ip_network(raw, strict=False))
            except ValueError:
                continue
        return networks

    @property
    def using_default_secrets(self) -> bool:
        return self.secret_key in {"insecure-change-me", "change-me-to-a-long-random-string"}

    @property
    def using_legacy_password_hash(self) -> bool:
        """Only the 0.7 hash is set: it applies until WCM_ADMIN_PASSWORD is filled in."""
        return not self.admin_password and bool(self.admin_password_hash)

    @property
    def insecure_reasons(self) -> list[str]:
        reasons: list[str] = []
        if self.using_default_secrets or len(self.secret_key) < 32:
            reasons.append(
                "WCM_SECRET_KEY is a default or shorter than 32 characters; "
                "sessions and stored credentials are not protected"
            )
        if not self.using_legacy_password_hash and (
            self.admin_password == "admin" or len(self.admin_password) < 12
        ):
            reasons.append(
                "WCM_ADMIN_PASSWORD is empty, 'admin' or shorter than 12 characters; "
                "set a strong WCM_ADMIN_PASSWORD"
            )
        return reasons

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.snapshot_dir,
            self.tmp_dir,
            self.fallback_dir,
            self.preview_dir,
            self.backup_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings
