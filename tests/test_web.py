from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.crypto import decrypt
from app.db import SessionLocal
from app.models import Camera, Destination


@pytest.fixture(scope="module")
def client():
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def clear_rate_limit():
    from app.web.auth import _attempts

    _attempts.clear()


def token_from(html: str) -> str:
    match = re.search(r'name="_csrf" value="([^"]+)"', html)
    assert match, html[:500]
    return match.group(1)


def login(client: TestClient) -> str:
    client.cookies.clear()
    page = client.get("/login")
    assert page.status_code == 200
    token = token_from(page.text)
    response = client.post(
        "/login",
        data={
            "username": "admin",
            "password": "admin",
            "_csrf": token,
            "next": "/",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    return token


def test_unauthenticated_redirect_and_csrf(client):
    client.cookies.clear()
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert "/login" in response.headers["location"]

    response = client.post(
        "/login",
        data={"username": "admin", "password": "admin"},
        follow_redirects=False,
    )
    assert response.status_code == 403


def test_login_and_crud_flow(client):
    login(client)
    dashboard = client.get("/")
    assert dashboard.status_code == 200
    token = token_from(dashboard.text)

    destination_response = client.post(
        "/destinations/new",
        data={
            "name": "web-dest",
            "protocol": "sftp",
            "ftps_mode": "explicit",
            "host": "127.0.0.1",
            "port": "22",
            "username": "user",
            "auth_type": "password",
            "password": "secret-password",
            "base_dir": "/srv/cams",
            "verify_tls": "on",
            "atomic_upload": "on",
            "upload_mode": "immediate",
            "upload_interval_seconds": "300",
            "max_batch_size": "50",
            "max_attempts": "3",
            "max_age_hours": "24",
            "failure_threshold": "2",
            "_csrf": token,
        },
        follow_redirects=False,
    )
    assert destination_response.status_code == 303

    with SessionLocal() as db:
        destination = db.query(Destination).one()
        destination_id = destination.id
        assert destination.enabled is False
        assert destination.password_enc
        assert destination.password_enc != "secret-password"
        assert decrypt(get_settings(), destination.password_enc) == "secret-password"

    camera_response = client.post(
        "/cameras/new",
        data={
            "name": "web-cam",
            "url": "http://127.0.0.1:9/snap.jpg",
            "auth_type": "none",
            "extra_headers": "{}",
            "verify_tls": "on",
            "timeout_seconds": "5",
            "interval_seconds": "10",
            "offset_seconds": "0",
            "enabled": "on",
            "failure_threshold": "1",
            "recovery_threshold": "2",
            "stale_threshold": "0",
            "local_filename_template": "{camera_slug}/{timestamp:%Y%m%d-%H%M%S}.jpg",
            "fallback_mode": "every_slot",
            f"link_{destination_id}_enabled": "on",
            f"link_{destination_id}_remote": "{camera_slug}",
            f"link_{destination_id}_archive": "{camera_slug}_{timestamp:%H%M%S}.jpg",
            f"link_{destination_id}_latest": "current.jpg",
            "_csrf": token,
        },
        follow_redirects=False,
    )
    assert camera_response.status_code == 303

    with SessionLocal() as db:
        camera = db.query(Camera).one()
        assert camera.name == "web-cam"
        assert len(camera.destination_links) == 1

    dashboard = client.get("/")
    assert "web-cam" in dashboard.text
    assert "web-dest" in dashboard.text

    edit = client.get(f"/destinations/{destination_id}/edit")
    assert edit.status_code == 200
    assert "secret-password" not in edit.text

    camera_edit = client.get(f"/cameras/{camera.id}/edit")
    assert camera_edit.status_code == 200


def test_invalid_numeric_form_returns_400(client):
    login(client)
    page = client.get("/cameras/new")
    token = token_from(page.text)
    response = client.post(
        "/cameras/new",
        data={
            "name": "bad-cam",
            "url": "http://camera/snap.jpg",
            "auth_type": "none",
            "extra_headers": "{}",
            "timeout_seconds": "not-a-number",
            "interval_seconds": "10",
            "_csrf": token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert b"must be a number" in response.content


def test_invalid_settings_preserves_submitted_values(client):
    token = login(client)
    page = client.get("/settings")
    token = token_from(page.text)
    response = client.post(
        "/settings",
        data={
            "_csrf": token,
            "smtp_enabled": "on",
            "smtp_host": "mail.example.test",
            "smtp_port": "587",
            "smtp_mode": "starttls",
            "telegram_enabled": "",
            "snapshot_retention_days": "30",
            "event_retention_days": "90",
            "stats_retention_days": "400",
            "cache_quota_mb": "0",
        },
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert 'value="mail.example.test"' in response.text
    assert "Enabled SMTP requires host, sender and recipients." in response.text


def test_csrf_required_on_mutation(client):
    token = login(client)
    response = client.post(
        "/destinations/new",
        data={"name": "no-csrf"},
        follow_redirects=False,
    )
    assert response.status_code == 403

    page = client.get("/destinations")
    token = token_from(page.text)
    response = client.post(
        "/destinations/new",
        data={
            "name": "bad-dest",
            "protocol": "ftps",
            "ftps_mode": "explicit",
            "host": "host",
            "port": "21",
            "auth_type": "key",
            "base_dir": "/x",
            "_csrf": token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert b"FTPS supports password authentication only" in response.content


def test_root_path_rendering(client):
    from app.main import app

    with TestClient(app, root_path="/webcams") as rooted:
        page = rooted.get("/login")
        assert page.status_code == 200
        assert 'href="/webcams/static/style.css"' in page.text
        assert 'src="/webcams/static/theme.js"' in page.text
        assert 'action="/webcams/login"' in page.text


def test_camera_form_has_vendor_url_presets(client):
    login(client)
    page = client.get("/cameras/new")
    assert page.status_code == 200
    for vendor in ("axis", "hikvision", "reolink", "dahua", "amcrest", "uniview"):
        assert f'data-camera-preset="{vendor}"' in page.text
    assert 'id="preset_resolution"' in page.text
    assert 'id="preset_compression"' in page.text


def test_new_destination_defaults_to_strict_host_keys(client):
    login(client)
    page = client.get("/destinations/new")
    assert page.status_code == 200
    assert 'name="strict_host_key" checked' in page.text


def test_theme_asset_is_served(client):
    response = client.get("/static/theme.js")
    assert response.status_code == 200
    assert "prefers-color-scheme" in response.text


def test_footer_links_to_source(client):
    login(client)
    page = client.get("/")
    assert page.status_code == 200
    assert 'href="https://github.com/reschcloud/webcam-manager"' in page.text


def test_logout_requires_csrf(client):
    token = login(client)
    response = client.post("/logout", data={}, follow_redirects=False)
    assert response.status_code == 403

    page = client.get("/")
    token = token_from(page.text)
    response = client.post("/logout", data={"_csrf": token}, follow_redirects=False)
    assert response.status_code == 303

    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
