# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""Event texts in the viewer's language (ADR 0034).

An event keeps its English text in ``message`` (for notifications and old rows) and the
untranslated message id with its parameters, so the GUI can show it in German or English::

    Event(kind="camera_offline", **event_text(N_("Camera {camera} is offline"), camera=name))
"""

from __future__ import annotations

import json

from .i18n import t


def event_text(message_id: str, /, **params: object) -> dict[str, str]:
    values = {key: str(value) for key, value in params.items()}
    return {
        "message": message_id.format(**values),
        "message_id": message_id,
        "message_params": json.dumps(values, ensure_ascii=False),
    }


def display(event) -> str:
    """The event text in the current language; the stored English text if it has no id."""
    message_id = getattr(event, "message_id", None)
    if not message_id:
        return event.message
    try:
        params = json.loads(event.message_params or "{}")
        return t(message_id, **params)
    except (ValueError, KeyError, IndexError, TypeError):
        return event.message
