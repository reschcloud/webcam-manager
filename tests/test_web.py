# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

import re
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from app.camera import FetchResult
from app.config import get_settings
from app.crypto import decrypt, encrypt
from app.db import SessionLocal
from app.imaging import make_placeholder
from app.models import Camera, Destination, Event, Snapshot


@pytest.fixture(scope="module")
def client():
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def clear_rate_limit():
    from app.web.auth import _attempts, _global_attempts

    _attempts.clear()
    _global_attempts.clear()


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


def create_camera(client: TestClient, token: str, name: str, **extra) -> httpx.Response:
    data = {
        "name": name,
        "url_scheme": "http",
        "url_host": "127.0.0.1:9",
        "variant_1_enabled": "on",
        "variant_1_name": "Default",
        "variant_1_path": "/snap.jpg",
        "variant_1_interval_minutes": "0.5",
        "auth_type": "none",
        "extra_headers": "{}",
        "verify_tls": "on",
        "timeout_seconds": "5",
        "enabled": "on",
        "failure_threshold": "1",
        "recovery_threshold": "2",
        "stale_threshold": "0",
        "fallback_mode": "every_slot",
        "_csrf": token,
    }
    data.update(extra)
    return client.post("/cameras/new", data=data, follow_redirects=False)


def test_unauthenticated_redirect_and_csrf(client):
    client.cookies.clear()
    response = client.get("/cameras", follow_redirects=False)
    assert response.status_code == 303
    assert "/login" in response.headers["location"]

    # A sign-in page that was open for too long: a new page, not a JSON error.
    response = client.post(
        "/login",
        data={"password": "admin"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("/login?expired=1")
    assert "Your session is expired" in client.get(response.headers["location"]).text
    assert client.get("/cameras", follow_redirects=False).status_code == 303


def test_login_checks_configured_username_and_password(client):
    client.cookies.clear()
    page = client.get("/login")
    assert 'name="username"' in page.text
    assert 'value="admin"' not in page.text
    assert 'autocomplete="username"' in page.text
    assert 'autocomplete="current-password"' in page.text
    assert "autofill-only" not in page.text
    token = token_from(page.text)
    wrong_password = client.post(
        "/login",
        data={"username": "admin", "password": "wrong", "_csrf": token},
        follow_redirects=False,
    )
    assert wrong_password.status_code == 400
    assert "user name or password is not correct" in wrong_password.text
    wrong_user = client.post(
        "/login",
        data={"username": "someone-else", "password": "admin", "_csrf": token},
        follow_redirects=False,
    )
    assert wrong_user.status_code == 400
    ok = client.post(
        "/login",
        data={"username": "admin", "password": "admin", "_csrf": token},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    assert client.get("/cameras", follow_redirects=False).status_code == 200


def test_admin_username_is_configurable(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_user", "operator")
    client.cookies.clear()
    page = client.get("/login")
    assert 'value="operator"' not in page.text
    token = token_from(page.text)
    wrong = client.post(
        "/login",
        data={"username": "admin", "password": "admin", "_csrf": token},
        follow_redirects=False,
    )
    assert wrong.status_code == 400
    ok = client.post(
        "/login",
        data={"username": "operator", "password": "admin", "_csrf": token},
        follow_redirects=False,
    )
    assert ok.status_code == 303


def test_changed_username_ends_existing_sessions(client, monkeypatch):
    login(client)
    assert client.get("/cameras", follow_redirects=False).status_code == 200
    monkeypatch.setattr(get_settings(), "admin_user", "operator")
    response = client.get("/cameras", follow_redirects=False)
    assert response.status_code == 303
    assert "expired=1" in response.headers["location"]


def test_changed_password_ends_existing_sessions(client, monkeypatch):
    login(client)
    assert client.get("/cameras", follow_redirects=False).status_code == 200
    monkeypatch.setattr(get_settings(), "admin_password", "a-new-password-2026")
    response = client.get("/cameras", follow_redirects=False)
    assert response.status_code == 303
    assert "/login" in response.headers["location"]


def test_plain_password_wins_over_legacy_hash(client, monkeypatch):
    from app.crypto import hash_password

    settings = get_settings()
    monkeypatch.setattr(settings, "admin_password_hash", hash_password("the-old-hashed-one"))
    client.cookies.clear()
    token = token_from(client.get("/login").text)
    old = client.post(
        "/login",
        data={"username": "admin", "password": "the-old-hashed-one", "_csrf": token},
        follow_redirects=False,
    )
    assert old.status_code == 400
    login(client)

    # Only the 0.7 hash left: it still signs in until WCM_ADMIN_PASSWORD is set.
    monkeypatch.setattr(settings, "admin_password", "")
    client.cookies.clear()
    token = token_from(client.get("/login").text)
    ok = client.post(
        "/login",
        data={"username": "admin", "password": "the-old-hashed-one", "_csrf": token},
        follow_redirects=False,
    )
    assert ok.status_code == 303


def test_dashboard_is_public_and_hides_admin_details(client):
    login(client)
    token = token_from(client.get("/cameras").text)
    response = create_camera(client, token, "public-cam")
    assert response.status_code == 303
    with SessionLocal() as db:
        camera = db.query(Camera).filter_by(name="public-cam").one()
        camera.last_error = "connect to 10.0.0.7 failed"
        camera.is_offline = True
        event = Event(kind="camera_offline", message="secret-host.internal unreachable")
        destination = Destination(name="nas.internal", protocol="sftp", host="nas", is_offline=True)
        db.add_all([event, destination])
        db.commit()
        camera_id, event_id, destination_id = camera.id, event.id, destination.id
    signed_in = client.get("/").text
    assert "secret-host.internal" in signed_in
    assert "nas.internal" in signed_in

    client.cookies.clear()
    page = client.get("/", follow_redirects=False)
    assert page.status_code == 200
    assert "public-cam" in page.text
    assert "Sign in" in page.text
    assert "secret-host.internal" not in page.text
    assert "nas.internal" not in page.text
    with SessionLocal() as db:
        # A background preview fetch can replace the error text. Check the stored one.
        last_error = db.get(Camera, camera_id).last_error
    assert last_error
    assert last_error not in page.text
    assert f"/cameras/{camera_id}/edit" not in page.text
    assert "Sign out" not in page.text
    # The preview route is public (404 here only because no image exists yet).
    image = client.get(f"/cameras/{camera_id}/latest.jpg", follow_redirects=False)
    assert image.status_code == 404
    # Other camera routes still need a session.
    edit = client.get(f"/cameras/{camera_id}/edit", follow_redirects=False)
    assert edit.status_code == 303

    with SessionLocal() as db:
        db.delete(db.get(Event, event_id))
        db.delete(db.get(Destination, destination_id))
        db.delete(db.get(Camera, camera_id))
        db.commit()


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
            "url_scheme": "http",
            "url_host": "127.0.0.1:9",
            "variant_1_enabled": "on",
            "variant_1_name": "Default",
            "variant_1_path": "/snap.jpg",
            "variant_1_interval_minutes": "0.5",
            "auth_type": "none",
            "extra_headers": "{}",
            "verify_tls": "on",
            "timeout_seconds": "5",
            "enabled": "on",
            "failure_threshold": "1",
            "recovery_threshold": "2",
            "stale_threshold": "0",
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


def test_camera_without_destination_can_be_created_and_previewed(client):
    login(client)
    page = client.get("/cameras")
    token = token_from(page.text)
    response = create_camera(client, token, "solo-cam")
    assert response.status_code == 303

    with SessionLocal() as db:
        camera = db.query(Camera).filter_by(name="solo-cam").one()
        camera_id = camera.id
        assert camera.destination_links == []

    assert client.get(f"/cameras/{camera_id}/latest.jpg").status_code == 404

    edit = client.get(f"/cameras/{camera_id}/edit")
    assert edit.status_code == 200
    assert "No destination. The images stay on this server." in edit.text
    assert 'id="variant_1_test"' in edit.text
    assert "Parameter Sets" in edit.text

    with SessionLocal() as db:
        relative = f"solo-cam/manual-{camera_id}.jpg"
        path = get_settings().snapshot_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake-jpeg")
        db.add(
            Snapshot(
                camera_id=camera_id,
                slot_at=datetime(2026, 1, 1, 12, 0),
                status="ok",
                local_path=relative,
            )
        )
        db.commit()

    preview = client.get(f"/cameras/{camera_id}/latest.jpg")
    assert preview.status_code == 200
    assert preview.content == b"fake-jpeg"

    listing = client.get("/cameras")
    assert "solo-cam" in listing.text
    assert 'href="http://127.0.0.1:9/" target="_blank" rel="noopener noreferrer"' in listing.text
    assert 'href="http://127.0.0.1:9/"' in client.get(f"/cameras/{camera_id}/edit").text
    assert f"/cameras/{camera_id}/latest.jpg" in listing.text

    # A newer capture whose payload was removed after upload still wins: the
    # preview copy is served instead of the older cached file.
    with SessionLocal() as db:
        db.add(
            Snapshot(
                camera_id=camera_id,
                slot_at=datetime(2026, 1, 1, 13, 0),
                status="ok",
                local_path=None,
            )
        )
        db.commit()
        newest = (
            db.query(Snapshot).filter_by(camera_id=camera_id).order_by(Snapshot.id.desc()).first()
        )
        assert newest is not None
        newest_id = newest.id
    preview_path = get_settings().preview_dir / f"{camera_id}.jpg"
    preview_path.write_bytes(b"newest-jpeg")
    assert client.get(f"/cameras/{camera_id}/latest.jpg").content == b"newest-jpeg"
    for page_path in ("/", "/cameras", f"/cameras/{camera_id}/edit"):
        assert f"/cameras/{camera_id}/latest.jpg?v={newest_id}" in client.get(page_path).text


def test_camera_edit_can_clear_all_destinations(client):
    login(client)
    page = client.get("/cameras")
    token = token_from(page.text)
    response = create_camera(client, token, "clear-dest-cam")
    assert response.status_code == 303
    with SessionLocal() as db:
        camera = db.query(Camera).filter_by(name="clear-dest-cam").one()
        camera_id = camera.id

    edit = client.get(f"/cameras/{camera_id}/edit")
    token = token_from(edit.text)
    response = client.post(
        f"/cameras/{camera_id}/edit",
        data={
            "name": "clear-dest-cam",
            "url_scheme": "http",
            "url_host": "127.0.0.1:9",
            "variant_1_enabled": "on",
            "variant_1_name": "Default",
            "variant_1_path": "/snap.jpg",
            "variant_1_interval_minutes": "0.5",
            "auth_type": "none",
            "extra_headers": "{}",
            "verify_tls": "on",
            "timeout_seconds": "5",
            "enabled": "on",
            "failure_threshold": "1",
            "recovery_threshold": "2",
            "stale_threshold": "0",
            "fallback_mode": "every_slot",
            "_csrf": token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    with SessionLocal() as db:
        camera = db.get(Camera, camera_id)
        assert camera is not None
        assert camera.destination_links == []


def test_invalid_numeric_form_returns_400(client):
    login(client)
    page = client.get("/cameras/new")
    token = token_from(page.text)
    response = client.post(
        "/cameras/new",
        data={
            "name": "bad-cam",
            "url_scheme": "http",
            "url_host": "127.0.0.1:9",
            "variant_1_enabled": "on",
            "variant_1_name": "Default",
            "variant_1_path": "/snap.jpg",
            "variant_1_interval_minutes": "0.5",
            "auth_type": "none",
            "extra_headers": "{}",
            "timeout_seconds": "not-a-number",
            "_csrf": token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert b"Request timeout (seconds) must be an integer." in response.content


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
    assert "Email needs a server, sender and recipients." in response.text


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
    assert b"FTPS uses only password authentication" in response.content


def test_root_path_rendering(client):
    from app.main import app

    with TestClient(app, root_path="/webcams") as rooted:
        page = rooted.get("/login")
        assert page.status_code == 200
        assert 'href="/webcams/static/style.css"' in page.text
        assert 'src="/webcams/static/theme.js"' in page.text
        assert 'action="/webcams/login"' in page.text


def test_camera_form_has_simplified_sections_and_live_controls(client):
    login(client)
    page = client.get("/cameras/new")
    assert page.status_code == 200
    assert 'name="variant_1_interval_minutes"' in page.text
    assert 'name="variant_1_random_offset_seconds"' in page.text
    assert 'name="url_scheme"' in page.text
    assert 'id="camera_base_scheme"' in page.text
    assert 'name="url_host"' in page.text
    assert 'id="camera_base_host"' in page.text
    assert 'id="variant_1_path"' in page.text
    assert 'id="variant_1_summary"' in page.text
    assert 'id="variant_1_test"' in page.text
    assert 'data-preview-url="/cameras/preview"' in page.text
    assert 'id="variant_1_vendor"' in page.text
    assert 'data-interval-minutes="5"' in page.text
    assert 'class="field-help"' in page.text
    assert 'class="tip"' not in page.text
    assert 'id="source"' in page.text
    assert 'id="parameter-sets"' in page.text
    assert 'id="destinations"' in page.text
    assert 'id="monitoring"' in page.text


def test_camera_form_supports_three_parameter_sets(client):
    login(client)
    page = client.get("/cameras/new")
    assert page.status_code == 200
    for slot in (1, 2, 3):
        assert f'name="variant_{slot}_name"' in page.text
        assert f'name="variant_{slot}_path"' in page.text
        assert f'name="variant_{slot}_interval_minutes"' in page.text
        assert "local_filename_template" not in page.text

    for slot in (2, 3):
        marker = f'name="variant_{slot}_name"'
        snippet = page.text[page.text.index(marker) - 120 : page.text.index(marker) + 120]
        assert "required" not in snippet


def test_camera_url_parts_are_composed_and_saved(client):
    login(client)
    page = client.get("/cameras")
    token = token_from(page.text)
    response = create_camera(
        client,
        token,
        "parts-cam",
        url_scheme="https",
        url_host="camera.local:8443",
        variant_1_path="snap.jpg?channel=1",
    )
    assert response.status_code == 303

    with SessionLocal() as db:
        camera = db.query(Camera).filter_by(name="parts-cam").one()
        assert camera.url == "https://camera.local:8443/snap.jpg?channel=1"
        assert len(camera.variants) == 1
        camera_id = camera.id

    edit = client.get(f"/cameras/{camera_id}/edit")
    assert '<option value="https" selected>https</option>' in edit.text
    assert 'id="camera_base_host" value="camera.local:8443"' in edit.text
    assert 'name="variant_1_path"' in edit.text
    assert 'value="/snap.jpg?channel=1"' in edit.text


def test_camera_preview_uses_unsaved_form_values(client, monkeypatch):
    login(client)
    page = client.get("/cameras/new")
    token = token_from(page.text)
    seen = {}

    async def fake_fetch(runtime, settings):
        seen["url"] = runtime.url
        seen["auth"] = runtime.auth_type
        seen["timeout"] = runtime.timeout_seconds
        return FetchResult(
            ok=True,
            data=make_placeholder("preview", datetime(2026, 1, 1, 12, 0)),
            status_code=200,
            duration_ms=12,
        )

    monkeypatch.setattr("app.web.cameras.fetch_snapshot", fake_fetch)
    response = client.post(
        "/cameras/preview",
        data={
            "_csrf": token,
            "name": "preview-cam",
            "url_scheme": "https",
            "url_host": "camera.local:8443",
            "url_path": "/snap.jpg?channel=1",
            "auth_type": "none",
            "extra_headers": "{}",
            "verify_tls": "on",
            "timeout_seconds": "5",
        },
        follow_redirects=False,
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-wcm-duration-ms"] == "12"
    assert seen == {
        "url": "https://camera.local:8443/snap.jpg?channel=1",
        "auth": "none",
        "timeout": 5,
    }


def test_camera_preview_clamps_timeout_and_rejects_userinfo(client, monkeypatch):
    login(client)
    page = client.get("/cameras/new")
    token = token_from(page.text)
    seen = {}

    async def fake_fetch(runtime, settings):
        seen["timeout"] = runtime.timeout_seconds
        return FetchResult(
            ok=True,
            data=make_placeholder("preview", datetime(2026, 1, 1, 12, 0)),
            status_code=200,
            duration_ms=1,
        )

    monkeypatch.setattr("app.web.cameras.fetch_snapshot", fake_fetch)
    response = client.post(
        "/cameras/preview",
        data={
            "_csrf": token,
            "name": "preview-cam",
            "url": "http://camera.local/snap.jpg",
            "auth_type": "none",
            "extra_headers": "{}",
            "timeout_seconds": "3600",
        },
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert seen["timeout"] == 30

    response = client.post(
        "/cameras/preview",
        data={
            "_csrf": token,
            "name": "preview-cam",
            "url": "http://user:secret@camera.local/snap.jpg",
            "auth_type": "none",
            "extra_headers": "{}",
            "timeout_seconds": "5",
        },
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "credentials" in response.json()["error"]
    assert "secret" not in response.text


def test_camera_preview_does_not_reuse_secret_for_changed_host(client, monkeypatch):
    login(client)
    with SessionLocal() as db:
        camera = Camera(
            name="secret-cam",
            url="http://camera.local/snap.jpg",
            auth_type="digest",
            username="user",
            password_enc=encrypt(get_settings(), "stored-secret"),
        )
        db.add(camera)
        db.commit()
        camera_id = camera.id

    page = client.get(f"/cameras/{camera_id}/edit")
    token = token_from(page.text)
    response = client.post(
        "/cameras/preview",
        data={
            "_csrf": token,
            "camera_id": str(camera_id),
            "name": "secret-cam",
            "url": "http://other.local/snap.jpg",
            "auth_type": "digest",
            "username": "user",
            "password": "",
            "extra_headers": "{}",
            "timeout_seconds": "5",
        },
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "re-enter" in response.json()["error"]
    assert "stored-secret" not in response.text


def test_camera_url_with_userinfo_is_rejected(client):
    login(client)
    page = client.get("/cameras")
    token = token_from(page.text)
    response = create_camera(
        client,
        token,
        "userinfo-cam",
        url_host="user:secret@camera.local",
    )
    assert response.status_code == 400
    assert "do not put a user name or password in the URL" in response.text
    assert "user:secret@" not in response.text


def test_camera_interval_minutes_and_random_offset_are_saved(client):
    login(client)
    page = client.get("/cameras")
    token = token_from(page.text)
    response = create_camera(
        client,
        token,
        "minutes-cam",
        variant_1_interval_minutes="2.5",
        variant_1_random_offset_seconds="20",
    )
    assert response.status_code == 303

    with SessionLocal() as db:
        camera = db.query(Camera).filter_by(name="minutes-cam").one()
        assert camera.interval_seconds == 150
        assert camera.random_offset_seconds == 20
        camera_id = camera.id

    edit = client.get(f"/cameras/{camera_id}/edit")
    assert edit.status_code == 200
    assert 'value="2.5"' in edit.text


def test_camera_supports_multiple_parameter_sets(client):
    login(client)
    page = client.get("/cameras")
    token = token_from(page.text)
    response = create_camera(
        client,
        token,
        "multi-cam",
        variant_1_enabled="on",
        variant_1_name="Small",
        url_host="camera.local",
        variant_1_path="/small.jpg",
        variant_1_interval_minutes="1",
        variant_2_enabled="on",
        variant_2_name="Large",
        variant_2_path="/large.jpg",
        variant_2_interval_minutes="5",
    )
    assert response.status_code == 303

    with SessionLocal() as db:
        camera = db.query(Camera).filter_by(name="multi-cam").one()
        assert [variant.name for variant in camera.variants] == ["Small", "Large"]
        assert [variant.url for variant in camera.variants] == [
            "http://camera.local/small.jpg",
            "http://camera.local/large.jpg",
        ]
        assert [variant.interval_seconds for variant in camera.variants] == [60, 300]
        assert camera.url == "http://camera.local/small.jpg"
        assert camera.interval_seconds == 60


def test_message_link_saves_the_selected_parameter_set(client):
    login(client)
    with SessionLocal() as db:
        destination = Destination(
            name="set-chat", protocol="telegram", host="", port=0, base_dir="/", recipients="1"
        )
        db.add(destination)
        db.commit()
        destination_id = destination.id
    token = token_from(client.get("/cameras").text)
    response = create_camera(
        client,
        token,
        "set-cam",
        variant_1_enabled="on",
        variant_1_name="Small",
        url_host="camera.local",
        variant_1_path="/small.jpg",
        variant_1_interval_minutes="1",
        variant_2_enabled="on",
        variant_2_name="Large",
        variant_2_path="/large.jpg",
        variant_2_interval_minutes="5",
        **{f"link_{destination_id}_enabled": "on", f"link_{destination_id}_message_set": "2"},
    )
    assert response.status_code == 303
    with SessionLocal() as db:
        camera = db.query(Camera).filter_by(name="set-cam").one()
        link = camera.destination_links[0]
        assert link.message_variant is not None
        assert link.message_variant.name == "Large"
        camera_id = camera.id
    page = client.get(f"/cameras/{camera_id}/edit")
    assert f'name="link_{destination_id}_message_set"' in page.text
    assert 'value="2" selected' in page.text


def test_camera_uses_one_base_address_for_all_parameter_sets(client):
    login(client)
    page = client.get("/cameras")
    token = token_from(page.text)
    response = create_camera(
        client,
        token,
        "base-cam",
        url_scheme="https",
        url_host="camera.local:8443",
        variant_1_enabled="on",
        variant_1_name="Small",
        variant_1_path="/axis-cgi/jpg/image.cgi?resolution=1280x720",
        variant_1_interval_minutes="1",
        variant_2_enabled="on",
        variant_2_name="Large",
        variant_2_path="/axis-cgi/jpg/image.cgi?resolution=1920x1080",
        variant_2_interval_minutes="5",
    )
    assert response.status_code == 303

    with SessionLocal() as db:
        camera = db.query(Camera).filter_by(name="base-cam").one()
        assert [variant.url for variant in camera.variants] == [
            "https://camera.local:8443/axis-cgi/jpg/image.cgi?resolution=1280x720",
            "https://camera.local:8443/axis-cgi/jpg/image.cgi?resolution=1920x1080",
        ]


def test_link_preview_renders_each_parameter_set(client):
    login(client)
    with SessionLocal() as db:
        destination = Destination(
            name="preview-dest",
            protocol="sftp",
            host="server",
            username="user",
            base_dir="/srv/cams",
            enabled=True,
            upload_mode="immediate",
            upload_interval_seconds=300,
            max_batch_size=50,
            max_attempts=3,
            max_age_hours=24,
            failure_threshold=1,
        )
        db.add(destination)
        db.commit()
        destination_id = destination.id

    page = client.get("/cameras/new")
    token = token_from(page.text)
    response = client.post(
        "/cameras/link-preview",
        data={
            "_csrf": token,
            "name": "preview-cam",
            "variant_1_enabled": "on",
            "variant_1_name": "Small",
            "variant_1_url": "http://camera.local/small.jpg",
            "variant_1_interval_minutes": "1",
            "variant_2_enabled": "on",
            "variant_2_name": "Large",
            "variant_2_url": "http://camera.local/large.jpg",
            "variant_2_interval_minutes": "5",
            f"link_{destination_id}_enabled": "on",
            f"link_{destination_id}_remote": "{camera_slug}",
            f"link_{destination_id}_archive": "{variant_slug}.jpg",
            f"link_{destination_id}_latest": "{variant_slug}-latest.jpg",
        },
        follow_redirects=False,
    )
    assert response.status_code == 200
    rows = response.json()["destinations"][str(destination_id)]
    assert [(row["variant"], row["archive"], row["latest"]) for row in rows] == [
        (
            "Small",
            "/srv/cams/preview-cam/small.jpg",
            "/srv/cams/preview-cam/small-latest.jpg",
        ),
        (
            "Large",
            "/srv/cams/preview-cam/large.jpg",
            "/srv/cams/preview-cam/large-latest.jpg",
        ),
    ]


def test_form_minutes_converts_decimal_and_falls_back():
    from app.web.common import form_minutes

    assert form_minutes({"interval_minutes": "2.5"}, "interval_minutes", 300) == 150
    assert form_minutes({}, "interval_minutes", 300, "interval_seconds") == 300
    assert (
        form_minutes({"interval_seconds": "42"}, "interval_minutes", 300, "interval_seconds") == 42
    )


def test_camera_form_has_vendor_select(client):
    login(client)
    page = client.get("/cameras/new")
    assert page.status_code == 200
    for vendor in ("axis", "hikvision", "reolink", "dahua", "amcrest", "uniview"):
        assert f'<option value="{vendor}">{vendor.title()}</option>' in page.text
    assert 'id="variant_1_resolution"' in page.text
    assert 'id="variant_1_compression"' in page.text
    assert "data-camera-preset" not in page.text


def test_new_destination_defaults_to_strict_host_keys(client):
    login(client)
    page = client.get("/destinations/new")
    assert page.status_code == 200
    assert 'name="strict_host_key" checked' in page.text


def test_csp_allows_blob_preview_images(client):
    response = client.get("/login")
    assert "img-src 'self' data: blob:" in response.headers["content-security-policy"]


def test_theme_asset_is_served(client):
    response = client.get("/static/theme.js")
    assert response.status_code == 200
    assert "prefers-color-scheme" in response.text


def test_footer_shows_version_only_when_signed_in(client):
    login(client)
    page = client.get("/")
    assert page.status_code == 200
    assert "Webcam Manager 0." in page.text
    assert "https://resch.cloud" in page.text
    assert "https://github.com/reschcloud/webcam-manager" in page.text
    client.cookies.clear()
    assert '<footer class="footer">' not in client.get("/login").text
    public = client.get("/").text
    assert '<footer class="footer">' in public
    assert "https://resch.cloud" in public
    assert "Webcam Manager 0." not in public


def test_footer_shows_update_only_to_admin(client, monkeypatch):
    from app import updatecheck

    monkeypatch.setattr(
        updatecheck, "_latest", updatecheck.Release("99.0.0", "https://github.com/x")
    )
    login(client)
    assert "Version 99.0.0 is available" in client.get("/").text
    client.cookies.clear()
    assert "Version 99.0.0 is available" not in client.get("/").text


def test_dashboard_has_lightbox_for_cameras_with_images(client):
    login(client)
    token = token_from(client.get("/cameras").text)
    assert create_camera(client, token, "tile-cam").status_code == 303
    with SessionLocal() as db:
        camera_id = db.query(Camera).filter_by(name="tile-cam").one().id
        db.add(Snapshot(camera_id=camera_id, slot_at=datetime(2026, 1, 1, 12, 0), status="ok"))
        db.commit()

    # Signed in: the tile opens the camera settings, the zoom button the lightbox.
    page = client.get("/").text
    assert 'id="lightbox"' in page
    assert f'href="/cameras/{camera_id}/edit"' in page
    assert 'class="cam-zoom"' in page

    # Signed out: no zoom button; the whole tile opens the lightbox.
    client.cookies.clear()
    page = client.get("/").text
    assert 'id="lightbox"' in page
    assert 'class="cam-zoom"' not in page
    assert f'href="/cameras/{camera_id}/edit"' not in page
    assert re.search(
        rf'<a class="cam" href="/cameras/{camera_id}/latest\.jpg\?v=\d+"\s+data-lightbox-src=', page
    )


def test_logout_requires_csrf(client):
    token = login(client)
    response = client.post("/logout", data={}, follow_redirects=False)
    assert response.status_code == 403

    page = client.get("/")
    token = token_from(page.text)
    response = client.post("/logout", data={"_csrf": token}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"

    response = client.get("/cameras", follow_redirects=False)
    assert response.status_code == 303


def test_camera_page_offers_duplicate_for_camera_and_sets(client):
    login(client)
    token = token_from(client.get("/cameras").text)
    assert create_camera(client, token, "copyable-cam").status_code == 303
    with SessionLocal() as db:
        camera_id = db.query(Camera).filter_by(name="copyable-cam").one().id

    edit = client.get(f"/cameras/{camera_id}/edit")
    assert f'action="/cameras/{camera_id}/duplicate"' in edit.text
    assert 'data-duplicate-variant="1"' in edit.text

    response = client.post(
        f"/cameras/{camera_id}/duplicate",
        data={"_csrf": token_from(edit.text)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    with SessionLocal() as db:
        clone = db.query(Camera).filter_by(name="copyable-cam copy").one()
        assert clone.enabled is False
        original = db.query(Camera).filter_by(name="copyable-cam").one()
        assert [v.url for v in clone.variants] == [v.url for v in original.variants]
        assert response.headers["location"].endswith(f"/cameras/{clone.id}/edit")


def test_camera_web_url_links_only_the_origin():
    from app.web.common import _web_url

    assert _web_url("http://user:pw@cam.local:8080/snap.jpg?token=x") == "http://cam.local:8080/"
    assert _web_url("https://cam.local/cgi-bin/api.cgi?password=x") == "https://cam.local/"
    assert _web_url("http://[fe80::1]:81/snap.jpg") == "http://[fe80::1]:81/"
    assert _web_url("rtsp://cam.local/stream") == ""
    assert _web_url("") == ""


def _destination_form(token: str, **overrides) -> dict:
    data = {
        "_csrf": token,
        "name": "Mail",
        "protocol": "email",
        "recipients_email": "",
        "enabled": "on",
        "upload_mode": "interval",
        "upload_interval_minutes": "60",
        "max_attempts": "10",
        "max_age_hours": "24",
    }
    data.update(overrides)
    return data


def test_email_destination_needs_smtp_and_no_server_fields(client):
    from app import appsettings

    login(client)
    token = token_from(client.get("/destinations/new").text)
    response = client.post("/destinations/new", data=_destination_form(token))
    assert response.status_code == 400
    assert "First, set up the mail server in Settings." in response.text

    with SessionLocal() as db:
        appsettings.set_setting(db, "smtp_host", "smtp.example.com")
        appsettings.set_setting(db, "smtp_to", "ops@example.com")
        db.commit()

    bad = client.post(
        "/destinations/new", data=_destination_form(token, recipients_email="not-an-address")
    )
    assert bad.status_code == 400
    assert "This is not a correct email address: not-an-address" in bad.text

    ok = client.post(
        "/destinations/new",
        data=_destination_form(token, recipients_email="a@example.com; b@example.com"),
        follow_redirects=False,
    )
    assert ok.status_code == 303
    with SessionLocal() as db:
        destination = db.query(Destination).filter_by(name="Mail").one()
        assert destination.protocol == "email"
        assert destination.recipients == "a@example.com, b@example.com"
        assert destination.password_enc is None
        destination_id = destination.id

    listing = client.get("/destinations")
    assert "Email · a@example.com, b@example.com" in listing.text
    # The destination type has an MDI icon.
    assert 'class="mdi dest-icon dest-email"' in listing.text
    edit = client.get(f"/destinations/{destination_id}/edit")
    assert edit.status_code == 200
    assert ">a@example.com, b@example.com</textarea>" in edit.text

    # A camera links to it without any file name settings.
    response = create_camera(client, token, "mail-cam", **{f"link_{destination_id}_enabled": "on"})
    assert response.status_code == 303
    with SessionLocal() as db:
        camera = db.query(Camera).filter_by(name="mail-cam").one()
        assert [link.destination_id for link in camera.enabled_links] == [destination_id]
        camera_id = camera.id
    page = client.get(f"/cameras/{camera_id}/edit")
    assert (
        "Sends one image of this camera every 1 h: the newest image at the send time." in page.text
    )


def test_destination_upload_schedule_is_validated_and_shows_next_runs(client):
    login(client)
    token = token_from(client.get("/destinations/new").text)
    form = {
        "_csrf": token,
        "name": "Cron NAS",
        "protocol": "sftp",
        "host": "nas.local",
        "port": "22",
        "username": "cam",
        "auth_type": "password",
        "password": "pw",
        "base_dir": "/cams",
        "enabled": "on",
        "upload_mode": "schedule",
        "upload_schedule": "0 25 * * *",
        "max_attempts": "10",
        "max_age_hours": "24",
    }
    bad = client.post("/destinations/new", data=form)
    assert bad.status_code == 400
    assert "Schedule:" in bad.text and "minute hour day month weekday" in bad.text

    form["upload_schedule"] = "  0   8,12,18 * * * "
    ok = client.post("/destinations/new", data=form, follow_redirects=False)
    assert ok.status_code == 303
    with SessionLocal() as db:
        destination = db.query(Destination).filter_by(name="Cron NAS").one()
        assert destination.upload_mode == "schedule"
        assert destination.upload_schedule == "0 8,12,18 * * *"
        destination_id = destination.id
    page = client.get(f"/destinations/{destination_id}/edit")
    assert "Next: " in page.text
    assert ":00, " in page.text


def test_favicon_is_linked_and_served_without_login(client):
    client.cookies.clear()
    page = client.get("/login")
    assert 'rel="icon" href="/static/favicon.svg"' in page.text
    icon = client.get("/static/favicon.svg")
    assert icon.status_code == 200
    assert icon.headers["content-type"].startswith("image/svg+xml")


def test_settings_upload_preview_and_camera_override(client):
    import io as _io

    from PIL import Image as _Image

    from app import storage

    def _png(color):
        out = _io.BytesIO()
        _Image.new("RGB", (64, 36), color).save(out, format="PNG")
        return out.getvalue()

    settings = get_settings()
    storage.delete_default_fallback(settings)
    login(client)
    generated = client.get("/settings/placeholder.jpg")
    assert generated.status_code == 200
    assert generated.headers["content-type"] == "image/jpeg"

    page = client.get("/settings")
    assert 'data-file-preview="default_placeholder_preview"' in page.text
    token = token_from(page.text)
    response = client.post(
        "/settings",
        data={"_csrf": token, "snapshot_retention_days": "30"},
        files={"fallback_image": ("red.png", _png((200, 0, 0)), "image/png")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    try:
        stored = storage.default_fallback_path(settings).read_bytes()
        assert client.get("/settings/placeholder.jpg").content == stored

        create_camera(client, token_from(client.get("/cameras/new").text), "ph-cam")
        with SessionLocal() as db:
            camera = db.query(Camera).filter_by(name="ph-cam").one()
            camera_id = camera.id
        # Without its own image, the camera previews the global placeholder.
        assert client.get(f"/cameras/{camera_id}/placeholder.jpg").content == stored
        edit = client.get(f"/cameras/{camera_id}/edit")
        assert f'src="/cameras/{camera_id}/placeholder.jpg"' in edit.text
        assert "Uses the placeholder from" in edit.text

        # Removing the global image goes back to the generated one.
        response = client.post(
            "/settings",
            data={
                "_csrf": token_from(client.get("/settings").text),
                "snapshot_retention_days": "30",
                "clear_default_fallback": "on",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert not storage.default_fallback_path(settings).exists()
    finally:
        storage.delete_default_fallback(settings)


def test_dashboard_refreshes_itself(client):
    login(client)
    page = client.get("/")
    assert '<div id="dashboard" data-auto-refresh="30">' in page.text
    assert client.get("/static/app.js").text.count("function initAutoRefresh") == 1
