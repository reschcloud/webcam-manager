# 0023 – Simplified camera form and safe preview

- Status: accepted
- Date: 2026-12-03

## Context

The camera form had grown into a mirror of the database model: seven cards, more than
thirty controls, four URL surfaces, mixed minute/second units, and over twenty
hover-only tooltip icons. Users could not see the primary task ("add a camera and
check that an image arrives") and the URL/preset interaction was error-prone. The
inline preview also reused stored credentials even when the host had been changed.

## Decision

- Structure the form around four tasks: **Image source**, **Schedule**, **Where images
  are uploaded** and **Monitoring & alerts**. Storage, request options, URL parts and
  advanced schedule fields are collapsed `<details>` sections.
- Use one editable **Snapshot URL** field as the source of truth. An optional
  "URL details" disclosure edits protocol, host and path/parameters and writes back to
  the URL. Full URLs can always be pasted directly.
- Vendor presets fill only the path and parameters. They never change the host or the
  authentication type. The usual auth mode is offered as an explicit button; changing
  resolution/compression updates the URL only while the generated path is unchanged.
- Rename ambiguous actions: **Test with these settings** tests unsaved form values and
  stores nothing; **Capture now** uses the saved configuration; **Test connection**
  belongs to destinations.
- Replace hover-only tooltips with concise visible inline help. Constraints such as
  "minimum 10 seconds" and "timeout shorter than interval" are visible near the field.
- Preview security: reject URL userinfo, clamp the preview timeout to 1–30 seconds,
  and reuse stored camera secrets only when scheme, host and port match the stored
  camera URL. A changed host requires re-entering the secret.
- Tables keep primary columns and actions visible on small screens; secondary columns
  are optional, actions are grouped and have accessible names.

## Consequences

- The common path has one required URL field and sensible defaults; advanced options
  remain available without dominating the page.
- Presets are predictable and cannot silently break an existing authentication setup.
- Credentials cannot be leaked to a new host through the preview endpoint.
- The form works without JavaScript for the core fields; URL parts, presets and live
  summaries are progressive enhancements.
- Inline help makes the form more verbose vertically, but only where the constraint is
  important and visible without hover.

## Alternatives

- Keep the three URL fields as equal inputs: too much friction for pasting URLs.
- Keep hover tooltips: inaccessible on touch and easy to miss.
- Automatically change auth when a preset is selected: destroys existing settings.
- Reuse stored secrets for any preview host: credential exfiltration risk.
