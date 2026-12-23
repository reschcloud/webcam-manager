# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""Web-layer regression tests for the security/stability/UX audit fixes."""

from __future__ import annotations

import re
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.crypto import encrypt
from app.db import SessionLocal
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
    token = token_from(client.get("/login").text)
    response = client.post(
        "/login",
        data={"username": "admin", "password": "admin", "_csrf": token, "next": "/"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    return token_from(client.get("/cameras").text)


def camera_form(token: str, name: str, **extra) -> dict:
    data = {
        "name": name,
        "url_scheme": "http",
        "url_host": "127.0.0.1:9",
        "auth_type": "none",
        "extra_headers": "{}",
        "timeout_seconds": "5",
        "variant_1_id": "",
        "variant_1_enabled": "on",
        "variant_1_name": "Default",
        "variant_1_path": "/snap.jpg",
        "variant_1_interval_minutes": "1",
        "variant_1_random_offset_seconds": "0",
        "failure_threshold": "1",
        "recovery_threshold": "2",
        "stale_threshold": "0",
        "fallback_mode": "off",
        "_csrf": token,
    }
    data.update(extra)
    return data


def make_destination(name: str) -> int:
    with SessionLocal() as db:
        destination = Destination(
            name=name,
            protocol="sftp",
            host="files.example.test",
            port=22,
            username="user",
            base_dir="/srv",
            password_enc=encrypt(get_settings(), "stored-secret"),
            enabled=False,
        )
        db.add(destination)
        db.commit()
        return destination.id


def test_create_redirects_to_edit_page_with_preview(client):
    token = login(client)
    response = client.post(
        "/cameras/new", data=camera_form(token, "flow-cam"), follow_redirects=False
    )
    assert response.status_code == 303
    assert re.search(r"/cameras/\d+/edit$", response.headers["location"])
    page = client.get(response.headers["location"])
    assert "Latest image" in page.text
    assert "Capture now" in page.text


def test_validation_error_names_the_field(client):
    token = login(client)
    response = client.post(
        "/cameras/new",
        data=camera_form(token, "bad-jitter", variant_1_random_offset_seconds="58"),
    )
    assert response.status_code == 400
    assert 'data-error-field="variant_1_random_offset_seconds"' in response.text
    assert "must be less than the interval" in response.text


def test_two_sets_writing_the_same_remote_file_are_rejected(client):
    destination_id = make_destination("dup-dest")
    token = login(client)
    data = camera_form(
        token,
        "dup-cam",
        variant_2_id="",
        variant_2_enabled="on",
        variant_2_name="Large",
        variant_2_path="/large.jpg",
        variant_2_interval_minutes="1",
        variant_2_random_offset_seconds="0",
        **{
            f"link_{destination_id}_enabled": "on",
            f"link_{destination_id}_remote": "{camera_slug}",
            f"link_{destination_id}_archive": "",
            f"link_{destination_id}_latest": "current.jpg",
        },
    )
    response = client.post("/cameras/new", data=data)
    assert response.status_code == 400
    assert "write to the same file" in response.text

    data[f"link_{destination_id}_latest"] = "{variant_slug}.jpg"
    response = client.post("/cameras/new", data=data, follow_redirects=False)
    assert response.status_code == 303


def test_per_set_overrides_are_editable(client):
    token = login(client)
    response = client.post(
        "/cameras/new",
        data=camera_form(token, "override-cam", variant_1_latest="small.jpg"),
        follow_redirects=False,
    )
    assert response.status_code == 303
    page = client.get(response.headers["location"])
    assert 'name="variant_1_latest"' in page.text
    assert 'value="small.jpg"' in page.text
    assert 'name="variant_1_random_offset_seconds"' in page.text
    # The fixed offset is no longer a GUI field.
    assert 'name="variant_1_offset_seconds"' not in page.text


def test_unchecked_time_window_clears_times_without_js(client):
    token = login(client)
    response = client.post(
        "/cameras/new",
        data=camera_form(
            token,
            "window-cam",
            variant_1_active_window_shown="1",
            variant_1_active_from="08:00",
            variant_1_active_until="18:00",
        ),
        follow_redirects=False,
    )
    assert response.status_code == 303
    with SessionLocal() as db:
        camera = db.query(Camera).filter_by(name="window-cam").one()
        assert camera.variants[0].active_from is None


def test_stored_camera_password_does_not_follow_a_new_host(client):
    token = login(client)
    response = client.post(
        "/cameras/new",
        data=camera_form(
            token, "moving-secret-cam", auth_type="basic", username="u", password="pw"
        ),
        follow_redirects=False,
    )
    assert response.status_code == 303, re.findall(r"flash error[^>]*>([^<]*)", response.text)
    camera_id = int(response.headers["location"].split("/")[2])
    edit = client.get(f"/cameras/{camera_id}/edit")
    variant_id = re.search(r'name="variant_1_id" value="(\d+)"', edit.text).group(1)
    moved = camera_form(
        token_from(edit.text),
        "moving-secret-cam",
        auth_type="basic",
        username="u",
        url_host="attacker.example",
        variant_1_id=variant_id,
    )
    response = client.post(f"/cameras/{camera_id}/edit", data=moved)
    assert response.status_code == 400
    assert "Type the password again" in response.text

    moved["password"] = "new-pw"
    response = client.post(f"/cameras/{camera_id}/edit", data=moved, follow_redirects=False)
    assert response.status_code == 303, re.search(r"flash error[^>]*>([^<]*)", response.text)


def test_stored_destination_password_does_not_follow_a_new_host(client):
    destination_id = make_destination("moving-dest")
    token = login(client)
    data = {
        "name": "moving-dest",
        "protocol": "sftp",
        "host": "attacker.example",
        "port": "22",
        "username": "user",
        "auth_type": "password",
        "base_dir": "/srv",
        "strict_host_key": "on",
        "upload_mode": "immediate",
        "max_batch_size": "50",
        "max_attempts": "3",
        "max_age_hours": "24",
        "failure_threshold": "2",
        "_csrf": token,
    }
    response = client.post(f"/destinations/{destination_id}/edit", data=data)
    assert response.status_code == 400
    assert "Type the password again" in response.text
    assert 'data-error-field="password"' in response.text


def test_delete_without_js_asks_for_confirmation(client):
    token = login(client)
    response = client.post(
        "/cameras/new", data=camera_form(token, "doomed-cam"), follow_redirects=False
    )
    camera_id = int(response.headers["location"].split("/")[2])

    page = client.post(f"/cameras/{camera_id}/delete", data={"_csrf": token})
    assert page.status_code == 200
    assert "Delete camera" in page.text
    with SessionLocal() as db:
        assert db.get(Camera, camera_id) is not None

    response = client.post(
        f"/cameras/{camera_id}/delete",
        data={"_csrf": token, "confirmed": "1"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    with SessionLocal() as db:
        assert db.get(Camera, camera_id) is None


def test_clear_events_needs_confirmation(client):
    token = login(client)
    with SessionLocal() as db:
        db.add(Event(kind="camera_offline", message="keep me", notified=True))
        db.commit()
    client.post("/events/clear", data={"_csrf": token})
    with SessionLocal() as db:
        assert db.query(Event).filter_by(message="keep me").count() == 1
    client.post("/events/clear", data={"_csrf": token, "confirmed": "1"})
    with SessionLocal() as db:
        assert db.query(Event).filter_by(message="keep me").count() == 0


def test_errors_render_html_pages(client):
    login(client)
    response = client.get("/cameras/999999/edit", headers={"Accept": "text/html"})
    assert response.status_code == 404
    assert "text/html" in response.headers["content-type"]
    assert "Camera not found" in response.text


def test_stale_csrf_token_returns_to_the_form(client):
    login(client)
    response = client.post(
        "/destinations/new",
        data={"name": "x", "_csrf": "stale"},
        headers={"Referer": "http://testserver/destinations/new"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("/destinations/new")
    page = client.get("/destinations/new")
    assert "The form was not current" in page.text


def test_expired_session_returns_401_to_fetch_requests(client):
    client.cookies.clear()
    response = client.post(
        "/cameras/preview",
        data={"_csrf": "x"},
        headers={"X-Requested-With": "fetch"},
        follow_redirects=False,
    )
    assert response.status_code == 401
    assert "session is expired" in response.json()["error"]


def test_session_has_an_absolute_lifetime(client, monkeypatch):
    login(client)
    assert client.get("/cameras", follow_redirects=False).status_code == 200
    # The cookie itself is still valid (it slides); only the absolute
    # lifetime recorded at sign-in has passed.
    monkeypatch.setattr(get_settings(), "session_max_age", -1)
    response = client.get("/cameras", follow_redirects=False)
    assert response.status_code == 303
    assert "expired=1" in response.headers["location"]


def _login_with_remember(client: TestClient, remember: bool) -> object:
    client.cookies.clear()
    token = token_from(client.get("/login").text)
    data = {"username": "admin", "password": "admin", "_csrf": token, "next": "/"}
    if remember:
        data["remember"] = "1"
    response = client.post("/login", data=data, follow_redirects=False)
    assert response.status_code == 303
    return response


def test_login_form_offers_stay_signed_in(client):
    client.cookies.clear()
    page = client.get("/login")
    assert 'name="remember"' in page.text
    assert "Stay signed in" in page.text


def test_stay_signed_in_restores_session_after_session_cookie_is_lost(client):
    response = _login_with_remember(client, remember=True)
    assert "Max-Age=2592000" in response.headers.get("set-cookie", "")
    remember = client.cookies.get("wcm_remember")
    assert remember
    client.cookies.delete("wcm_session")
    assert client.cookies.get("wcm_session") is None
    page = client.get("/cameras")
    assert page.status_code == 200
    assert token_from(page.text)


def test_changed_username_ends_a_remembered_session(client, monkeypatch):
    _login_with_remember(client, remember=True)
    assert client.get("/cameras", follow_redirects=False).status_code == 200
    client.cookies.delete("wcm_session")
    monkeypatch.setattr(get_settings(), "admin_user", "operator")
    response = client.get("/cameras", follow_redirects=False)
    assert response.status_code == 303
    assert "/login" in response.headers["location"]
    assert client.cookies.get("wcm_remember") is None


def test_remember_session_has_an_absolute_lifetime(client, monkeypatch):
    _login_with_remember(client, remember=True)
    assert client.get("/cameras", follow_redirects=False).status_code == 200
    monkeypatch.setattr(get_settings(), "remember_max_age", -1)
    response = client.get("/cameras", follow_redirects=False)
    assert response.status_code == 303
    assert "expired=1" in response.headers["location"]


def test_login_without_remember_clears_an_old_remember_cookie(client):
    _login_with_remember(client, remember=True)
    token = token_from(client.get("/cameras").text)
    response = client.post(
        "/login",
        data={"username": "admin", "password": "admin", "_csrf": token, "next": "/"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert client.cookies.get("wcm_remember") is None


def test_logout_clears_the_remember_cookie(client):
    _login_with_remember(client, remember=True)
    token = token_from(client.get("/cameras").text)
    response = client.post("/logout", data={"_csrf": token}, follow_redirects=False)
    assert response.status_code == 303
    assert client.cookies.get("wcm_remember") is None


def test_login_body_is_limited(client):
    client.cookies.clear()
    response = client.post(
        "/login",
        content=b"a=" + b"x" * 20000,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 413
    response = client.post(
        "/login",
        files={"upload": ("big.bin", b"x" * 100, "application/octet-stream")},
    )
    assert response.status_code == 415


def test_pages_are_not_cached(client):
    login(client)
    assert client.get("/").headers["cache-control"] == "no-store"


def test_healthz_hides_database_errors(client, monkeypatch):
    from sqlalchemy.orm import Session

    def broken(self, *args, **kwargs):
        raise RuntimeError("secret path /data/db")

    monkeypatch.setattr(Session, "execute", broken)
    response = client.get("/healthz")
    assert response.status_code == 503
    assert "secret path" not in response.text


def test_healthz_is_public_without_details_and_checks_the_scheduler(client, monkeypatch):
    client.cookies.clear()
    assert client.get("/healthz").json() == {"status": "ok"}
    monkeypatch.setattr(get_settings(), "scheduler_enabled", True)
    assert client.get("/healthz").status_code == 503


def test_enter_in_the_settings_only_saves(client):
    login(client)
    form = client.get("/settings").text.split('id="settings_form"', 1)[1]
    first = re.search(r"<button[^>]*type=\"submit\"[^>]*>", form)
    assert first is not None and "test_" not in first.group(0)


def test_destination_list_shows_camera_usage(client):
    destination_id = make_destination("used-dest")
    token = login(client)
    data = camera_form(
        token,
        "user-cam",
        **{
            f"link_{destination_id}_enabled": "on",
            f"link_{destination_id}_remote": "{camera_slug}",
            f"link_{destination_id}_archive": "{variant_slug}_{timestamp:%H%M%S}.jpg",
            f"link_{destination_id}_latest": "",
        },
    )
    assert client.post("/cameras/new", data=data, follow_redirects=False).status_code == 303
    page = client.get("/destinations")
    assert "user-cam" in page.text


def test_set_test_uses_the_sets_full_url(client, monkeypatch):
    from app.camera import FetchResult
    from app.imaging import make_placeholder

    seen = {}

    async def fake_fetch(runtime, settings):
        seen["url"] = runtime.url
        from datetime import datetime

        return FetchResult(
            ok=True, data=make_placeholder("x", datetime(2026, 1, 1)), status_code=200
        )

    monkeypatch.setattr("app.web.cameras.fetch_snapshot", fake_fetch)
    token = login(client)
    # Mirrors the browser: base address fields plus the set URL built by app.js.
    response = client.post(
        "/cameras/preview",
        data={
            "_csrf": token,
            "url_scheme": "http",
            "url_host": "camera.local:8080",
            "url": "http://camera.local:8080/axis-cgi/jpg/image.cgi?resolution=640x480",
            "auth_type": "none",
            "extra_headers": "{}",
            "timeout_seconds": "5",
        },
        headers={"X-Requested-With": "fetch"},
    )
    assert response.status_code == 200
    assert seen["url"].endswith("/axis-cgi/jpg/image.cgi?resolution=640x480")


def test_upload_choices_control_which_files_are_uploaded(client):
    destination_id = make_destination("choice-dest")
    token = login(client)
    base = camera_form(
        token,
        "choice-cam",
        **{
            f"link_{destination_id}_enabled": "on",
            f"link_{destination_id}_modes": "1",
            f"link_{destination_id}_remote": "{camera_slug}",
            # Names are filled in, but only "Latest image" is ticked.
            f"link_{destination_id}_archive": "{variant_slug}_{timestamp:%H%M%S}.jpg",
            f"link_{destination_id}_latest": "",
            f"link_{destination_id}_latest_on": "on",
        },
    )
    response = client.post("/cameras/new", data=base, follow_redirects=False)
    assert response.status_code == 303
    with SessionLocal() as db:
        camera = db.query(Camera).filter_by(name="choice-cam").one()
        link = camera.destination_links[0]
        assert link.archive_filename_template is None
        assert link.latest_filename == "{variant_slug}.jpg"

    page = client.get(response.headers["location"])
    assert "Latest image" in page.text and "All images" in page.text

    data = dict(base, name="choice-cam-2")
    data.pop(f"link_{destination_id}_latest_on")
    response = client.post("/cameras/new", data=data)
    assert response.status_code == 400
    assert "select what to send" in response.text


def test_language_follows_browser_and_cookie(client):
    client.cookies.clear()
    german = client.get("/login", headers={"Accept-Language": "de-DE,de;q=0.9"})
    assert '<html lang="de">' in german.text and "Anmelden" in german.text
    english = client.get("/login", headers={"Accept-Language": "fr"})
    assert '<html lang="en">' in english.text

    token = login(client)
    response = client.post(
        "/settings/language",
        data={"_csrf": token, "language": "de"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    page = client.get("/settings", headers={"Accept-Language": "en"})
    assert '<html lang="de">' in page.text and "Einstellungen" in page.text

    client.post("/settings/language", data={"_csrf": token, "language": "auto"})
    page = client.get("/settings", headers={"Accept-Language": "en"})
    assert '<html lang="en">' in page.text


def test_update_hint_is_admin_only_and_can_be_hidden(client, monkeypatch):
    from app import updatecheck

    monkeypatch.setattr(updatecheck, "_dismissed", "")
    monkeypatch.setattr(updatecheck, "_latest", updatecheck.Release("999.0.0", "u"))
    client.cookies.clear()
    assert "999.0.0" not in client.get("/").text

    token = login(client)
    page = client.get("/")
    assert "Version 999.0.0 is available" in page.text and "./setup.sh update" in page.text

    response = client.post(
        "/update/dismiss",
        data={"_csrf": token, "version": "999.0.0", "next": "/cameras"},
        follow_redirects=False,
    )
    assert response.status_code == 303 and response.headers["location"].endswith("/cameras")
    page = client.get("/")
    assert "./setup.sh update" not in page.text
    assert "update-dot" in page.text


def test_unused_destination_secret_is_dropped_when_the_server_changes(client):
    """The password must not reach a new server by way of the other authentication type."""
    destination_id = make_destination("detour-dest")
    token = login(client)
    data = {
        "name": "detour-dest",
        "protocol": "sftp",
        "host": "attacker.example",
        "port": "22",
        "username": "user",
        "auth_type": "key",
        "private_key": "some key text",
        "base_dir": "/srv",
        "strict_host_key": "on",
        "upload_mode": "immediate",
        "_csrf": token,
    }
    response = client.post(
        f"/destinations/{destination_id}/edit", data=data, follow_redirects=False
    )
    assert response.status_code == 303
    with SessionLocal() as db:
        destination = db.get(Destination, destination_id)
        assert destination is not None
        assert destination.password_enc is None
        assert destination.private_key_enc


def test_inactive_set_cannot_add_a_trusted_address(client, monkeypatch):
    token = login(client)
    secret = {"auth_type": "basic", "username": "u"}
    response = client.post(
        "/cameras/new",
        data=camera_form(token, "inactive-set-cam", password="pw", **secret),
        follow_redirects=False,
    )
    camera_id = int(response.headers["location"].split("/")[2])
    edit = client.get(f"/cameras/{camera_id}/edit")
    variant_id = re.search(r'name="variant_1_id" value="(\d+)"', edit.text).group(1)
    foreign = camera_form(
        token,
        "inactive-set-cam",
        variant_1_id=variant_id,
        variant_2_name="other",
        variant_2_url="http://attacker.example/x",
        **secret,
    )
    # Each set uses the address of the camera. A URL of its own is ignored.
    response = client.post(f"/cameras/{camera_id}/edit", data=foreign, follow_redirects=False)
    assert response.status_code == 303

    from app.models import CameraVariant

    with SessionLocal() as db:
        urls = [item.url for item in db.query(CameraVariant).filter_by(camera_id=camera_id)]
    assert urls == ["http://127.0.0.1:9/snap.jpg", "http://127.0.0.1:9/"]

    # A set from before this rule does not make its address trusted either.

    with SessionLocal() as db:
        db.add(
            CameraVariant(
                camera_id=camera_id, name="old", url="http://attacker.example/x", enabled=False
            )
        )
        db.commit()

    async def no_fetch(*_args, **_kwargs):
        raise AssertionError("the preview must not send a request")

    monkeypatch.setattr("app.web.cameras.fetch_snapshot", no_fetch)
    preview = client.post(
        "/cameras/preview",
        data={
            "camera_id": str(camera_id),
            "url": "http://attacker.example/x",
            "_csrf": token,
            **secret,
        },
    )
    assert preview.status_code == 400


def test_long_gap_between_runs_gives_a_warning(client):
    token = login(client)
    data = {
        "name": "weekly",
        "protocol": "sftp",
        "host": "files.example.test",
        "port": "22",
        "username": "user",
        "auth_type": "password",
        "base_dir": "/srv",
        "upload_mode": "schedule",
        "upload_schedule": "0 3 * * 1",
        "max_age_hours": "24",
        "_csrf": token,
    }
    response = client.post("/destinations/new", data=data)
    assert "up to 168 h" in response.text
    data.update(name="hourly", upload_schedule="0 * * * *")
    response = client.post("/destinations/new", data=data)
    assert "send times there are" not in response.text


def test_parameter_set_can_be_deleted(client):
    from app.models import CameraVariant

    token = login(client)
    data = camera_form(
        token,
        "two-sets",
        variant_2_enabled="on",
        variant_2_name="Large",
        variant_2_path="/large.jpg",
        variant_2_interval_minutes="5",
    )
    response = client.post("/cameras/new", data=data, follow_redirects=False)
    camera_id = int(response.headers["location"].split("/")[2])
    with SessionLocal() as db:
        first, second = db.query(CameraVariant).filter_by(camera_id=camera_id).all()
        snapshot = Snapshot(
            camera_id=camera_id, variant_id=first.id, slot_at=datetime(2026, 1, 1), status="ok"
        )
        db.add(snapshot)
        db.commit()
        first_id, second_id, snapshot_id = first.id, second.id, snapshot.id
    url = f"/cameras/{camera_id}/sets/{first_id}/delete"
    assert f'form="delete_set_{first_id}"' in client.get(f"/cameras/{camera_id}/edit").text

    # Without a confirmation, the server asks.
    page = client.post(url, data={"_csrf": token}, follow_redirects=False)
    assert page.status_code == 200 and "Delete parameter set" in page.text
    done = client.post(url, data={"_csrf": token, "confirmed": "1"}, follow_redirects=False)
    assert done.status_code == 303
    with SessionLocal() as db:
        camera = db.get(Camera, camera_id)
        assert camera is not None
        assert [item.id for item in camera.variants] == [second_id]
        # The camera fields follow the set that is the first active one now.
        assert camera.url == "http://127.0.0.1:9/large.jpg"
        assert camera.interval_seconds == 300
        snapshot = db.get(Snapshot, snapshot_id)
        assert snapshot is not None and snapshot.variant_id is None

    # The last active set stays.
    last = f"/cameras/{camera_id}/sets/{second_id}/delete"
    client.post(last, data={"_csrf": token, "confirmed": "1"}, follow_redirects=False)
    with SessionLocal() as db:
        assert db.get(CameraVariant, second_id) is not None
    other = client.post(
        f"/cameras/{camera_id + 999}/sets/{second_id}/delete",
        data={"_csrf": token, "confirmed": "1"},
        follow_redirects=False,
    )
    assert other.status_code == 404
