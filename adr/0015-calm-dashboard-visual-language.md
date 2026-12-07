# 0015 – Calm dashboard visual language aligned with microvms-acap

- Status: accepted
- Date: 2026-11-28

## Context

The operator already uses the Micro VMS ACAP interface, which has a deliberately
calm "car dashboard" style: one text size, quiet borderless surfaces, a single blue
accent, and status colors only where they carry meaning. Webcam Manager should feel
like part of the same product family.

## Decision

Reuse the visual tokens and rules from `microvms-acap`:

- `--fs: 15px` for all text, including headings, table cells and controls; hierarchy
  comes from weight and color, not font size.
- Dark and light token sets (`--bg`, `--surface`, `--surface-2/3`, `--text`, `--muted`,
  `--line`, `--accent`), shared by every rule. Default is the system preference.
- 14 px card radius, 10 px control radius, 40 px control height, no borders on cards,
  inputs or buttons. Subtle `--line` separators only inside tables.
- One blue accent (`#4d7cf5` dark, `#3e6ae1` light). Green, orange and red are used
  only for status badges, flashes and error text. Badges use a colored dot plus a soft
  background so text stays readable in light mode.
- Segmented control and pill buttons copied from the reference.
- Theme selection: Auto / Light / Dark in the top bar, stored in
  `localStorage["webcam-manager.theme"]`. The initial theme is applied by a small
  synchronous external `theme.js` before the first paint, not by an inline script,
  because the app keeps a strict CSP (`script-src 'self'`).
- `prefers-color-scheme` changes are followed while the preference is "Auto".
- `prefers-reduced-motion` disables transitions.

## Consequences

- The admin UI matches the operator's existing tool visually.
- One font size means long forms rely on spacing and grouping; cards, subcards and
  section headings carry the structure.
- Status color is never the only signal: badges also have text and a dot, and error
  text is explicit.
- A theme change is instant and does not flash on reload; it requires no build step.
- The palette is duplicated in CSS tokens rather than imported from the other project,
  because the two applications are deployed independently.

## Alternatives

- Keep the previous dark-only, gradient-heavy design: inconsistent with the operator's
  other tool.
- Inline theme bootstrap as in microvms-acap: would require weakening the CSP or adding
  a nonce/hash; an external blocking script achieves the same without that trade-off.
- Adopt a CSS framework: would not reproduce the specific calm token system and adds a
  build or CDN dependency.

## Update 0.2.1 – minimal layout

- One surface level: cards never nest; repeated items (parameter sets, destination
  links) are separated by lines, not by grey boxes.
- One primary button per view; buttons are outlined, primary filled, ghost for
  "Cancel", danger only for destructive actions.
- Field rows use CSS subgrid (label | control | help), so controls in a row align even
  when a label wraps. Labels are short; units go in parentheses, explanations in a
  single help line under the field. Placeholders are examples ("e.g. …"), never states.
- Each form section shows only what is needed to get an image uploaded; everything
  else sits behind one closed "Advanced" disclosure that opens automatically when it
  holds a non-default value or a validation error.
- Lists: the whole row links to the item; secondary actions live in one ⋯ menu. On
  phones list rows become two-line cards.
- The dashboard answers "is everything OK?": a status line, a list of current issues
  and a grid of camera images. Metric tiles were removed.
- Theme selection moved from the top bar to Settings → Appearance; the top bar holds
  only the brand (home), four sections and "Sign out".

## Update 0.5.1 – collapsed sections, one button height, colored destination icons

- Every disclosure (parameter sets, "Advanced", brand presets) starts closed. It opens
  only for a validation error from the server, or when the browser rejects a required
  field inside it. This replaces "opens automatically when it holds a non-default
  value".
- All outlined buttons have one height (`--control`); `.small` only narrows the
  padding. Chips (quick picks) stay pill-shaped toggles.
- Destination type icons have their own color (FTPS amber, SFTP teal, SCP slate,
  email magenta, Telegram blue). This is the only exception to "color only for status";
  the icon is always next to a text label.
- On phones the top navigation scrolls sideways and keeps the current page visible;
  page-head actions take the full width.
