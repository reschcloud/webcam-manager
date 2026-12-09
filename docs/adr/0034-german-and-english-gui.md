# 0034 – German and English GUI

- Status: accepted
- Date: 2026-12-09

## Context

The project standard requires German and English in every GUI, following the browser
language. Webcam Manager had an English-only GUI with texts in Jinja templates, Python
routes, `app.js` and stored event messages.

## Decision

- **Message ids are the English texts.** `t("Save settings")` in Python and templates,
  `N_()` to mark module-level constants that are translated where shown. Placeholders
  use `str.format` names: `t("Camera '{name}' is saved.", name=…)`. No English fragments
  are passed into other messages.
- `app/locales/de.json` maps ids to German. English needs no file.
  `tests/test_i18n.py` extracts all ids (Python AST, Jinja AST, `i18n.JS_MESSAGES`) and
  fails on missing or unused German texts, on different placeholders and on text in
  templates that does not go through `t()`.
- **Language of a request:** the cookie `wcm_lang` (Settings → Appearance: Auto, English,
  Deutsch), else `Accept-Language`, else English. A middleware puts it in a context
  variable, so `t()` needs no request argument.
- **JavaScript** gets its texts as a JSON block (`#i18n-data`) in the page; `app.js` looks
  them up by the English id. No inline script (CSP).
- **Events** store the English text in `message` plus `message_id` and `message_params`;
  the GUI shows them in the viewer's language (`app/eventtext.py`). Older events without
  an id stay English.
- **Notifications** (email, Telegram), logs, placeholder images and CLI output stay
  English: they have no viewer language, and one language keeps them searchable.
- Numbers and dates are formatted per language (`i18n.number`, `i18n.datetime_short`, …).

## Consequences

- Every new GUI text needs a German entry, or CI fails.
- The English text can be changed only together with its German entry.

## Alternatives considered

- **gettext `.po`/`.mo` files with Babel:** needs a compile step and tooling for two
  languages; a JSON file checked by a test is enough.
- **Symbolic keys (`settings.save`):** templates become harder to read, and the English
  text would need its own file.
