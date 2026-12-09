# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from types import SimpleNamespace

from app.web.common import camera_state, destination_state


def camera(**overrides):
    values = dict(
        enabled=True,
        is_offline=False,
        recovering=False,
        is_stale=False,
        last_success_at=None,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def destination(**overrides):
    values = dict(enabled=True, is_offline=False, last_success_at=None)
    values.update(overrides)
    return SimpleNamespace(**values)


def test_camera_states_are_consistent():
    assert camera_state(camera())["label"] == "pending"
    assert camera_state(camera(enabled=False))["label"] == "disabled"
    assert camera_state(camera(last_success_at="x"))["label"] == "online"
    assert camera_state(camera(is_offline=True, last_success_at="x"))["tone"] == "error"
    assert camera_state(camera(recovering=True))["label"] == "recovering"
    assert camera_state(camera(is_stale=True))["label"] == "frozen"


def test_destination_states_are_consistent():
    assert destination_state(destination())["label"] == "pending"
    assert destination_state(destination(enabled=False))["label"] == "disabled"
    assert destination_state(destination(last_success_at="x"))["label"] == "online"
    assert destination_state(destination(is_offline=True))["tone"] == "error"
