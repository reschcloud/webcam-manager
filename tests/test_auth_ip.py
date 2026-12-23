# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from ipaddress import ip_network

from app.web.auth import resolve_client_ip


def test_ignores_untrusted_forwarded_header():
    networks = [ip_network("10.0.0.0/8")]
    assert resolve_client_ip("192.0.2.10", "203.0.113.9", networks) == "192.0.2.10"


def test_takes_rightmost_untrusted_address():
    networks = [ip_network("10.0.0.0/8")]
    assert resolve_client_ip("10.0.0.2", "203.0.113.9, 198.51.100.7", networks) == "198.51.100.7"


def test_skips_trusted_proxy_hops():
    networks = [ip_network("10.0.0.0/8")]
    assert resolve_client_ip("10.0.0.3", "203.0.113.9, 10.0.0.2", networks) == "203.0.113.9"


def test_reads_all_forwarded_header_lines(monkeypatch):
    from starlette.requests import Request

    from app.web import auth

    settings = auth.get_settings()
    monkeypatch.setattr(settings, "trusted_proxies", "10.0.0.0/8")
    request = Request(
        {
            "type": "http",
            "client": ("10.0.0.2", 1234),
            "headers": [
                (b"x-forwarded-for", b"203.0.113.9"),
                (b"x-forwarded-for", b"198.51.100.7"),
            ],
        }
    )
    assert auth.client_ip(request) == "198.51.100.7"
