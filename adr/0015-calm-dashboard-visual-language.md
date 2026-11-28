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
