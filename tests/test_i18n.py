# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2
"""The German catalogue must cover every English message id, and nothing else (ADR 0034)."""

from __future__ import annotations

import ast
import json
import re
import string
from pathlib import Path

from jinja2 import Environment, nodes

from app import i18n

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
CATALOG = APP / "locales" / "de.json"
TRANSLATE_CALLS = {"t", "N_"}


def _python_ids() -> set[str]:
    ids: set[str] = set()
    for path in APP.rglob("*.py"):
        if "migrations" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            first = node.args[0]
            if name in TRANSLATE_CALLS and isinstance(first, ast.Constant):
                if isinstance(first.value, str):
                    ids.add(first.value)
    return ids


def _template_ids() -> set[str]:
    env = Environment()
    ids: set[str] = set()
    for path in (APP / "templates").glob("*.html"):
        tree = env.parse(path.read_text(encoding="utf-8"))
        for call in tree.find_all(nodes.Call):
            if (
                isinstance(call.node, nodes.Name)
                and call.node.name == "t"
                and call.args
                and isinstance(call.args[0], nodes.Const)
            ):
                ids.add(call.args[0].value)
    return ids


def message_ids() -> set[str]:
    return _python_ids() | _template_ids() | set(i18n.JS_MESSAGES)


def _placeholders(text: str) -> set[str]:
    return {field for _, field, _, _ in string.Formatter().parse(text) if field}


def test_catalogue_is_valid_json_object_of_strings():
    data = json.loads(CATALOG.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    assert all(isinstance(k, str) and isinstance(v, str) and v for k, v in data.items())


def test_every_message_has_a_german_text():
    missing = sorted(message_ids() - set(i18n.catalog("de")))
    assert not missing, "missing in app/locales/de.json:\n" + "\n".join(missing)


def test_no_unused_german_texts():
    unused = sorted(set(i18n.catalog("de")) - message_ids())
    assert not unused, "unused in app/locales/de.json:\n" + "\n".join(unused)


def test_placeholders_match():
    wrong = [
        key
        for key, value in i18n.catalog("de").items()
        if _placeholders(key) != _placeholders(value)
    ]
    assert not wrong, "placeholders differ:\n" + "\n".join(wrong)


_TEXT = re.compile(r">\s*([A-Za-z][^<>{}]*[A-Za-z.?!:])\s*<")


def test_templates_have_no_untranslated_text():
    """Text between tags must come from t(); product and protocol names may stay."""
    allowed = {
        "Webcam Manager",
        "Telegram",
        "GitHub",
        "resch.cloud",
        "STARTTLS",
        "SSL/TLS",
        "FTPS",
        "SFTP",
        "SCP",
        "HTTP",
        "HTTPS",
        "http",
        "https",
        "Axis",
        "Hikvision",
        "Reolink",
        "Dahua",
        "Amcrest",
        "Uniview",
    }
    found = []
    for path in (APP / "templates").glob("*.html"):
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for text in _TEXT.findall(line):
                if text.strip() not in allowed:
                    found.append(f"{path.name}:{line_no}: {text.strip()}")
    assert not found, "\n".join(found)


def test_translate_and_format():
    token = i18n.activate("de")
    try:
        assert i18n.t("Settings") == i18n.catalog("de")["Settings"]
        assert "3" in i18n.t("{n} min ago", n=3)
        assert i18n.t("not a message id {x}", x=1) == "not a message id 1"
    finally:
        i18n.deactivate(token)
    assert i18n.t("Settings") == "Settings"


def test_negotiate():
    assert i18n.negotiate(None, "de-AT,de;q=0.9,en;q=0.8") == "de"
    assert i18n.negotiate(None, "fr-FR,fr;q=0.9") == "en"
    assert i18n.negotiate("en", "de") == "en"
    assert i18n.negotiate("xx", "de") == "de"


def test_js_messages_match_app_js():
    """app.js may only use texts listed in i18n.JS_MESSAGES, and all of them."""
    source = (APP / "static" / "app.js").read_text(encoding="utf-8")
    used = set(re.findall(r"\bt\(\s*'((?:[^'\\]|\\.)*)'", source))
    used |= set(re.findall(r'\bt\(\s*"((?:[^"\\]|\\.)*)"', source))
    assert used == set(i18n.JS_MESSAGES)
