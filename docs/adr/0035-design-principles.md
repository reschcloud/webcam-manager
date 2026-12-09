# 0035 – Follow the shared design principles

- Status: accepted
- Date: 2026-12-09

## Context

The project standard points to DESIGN.md for all apps: calm surfaces, one text size,
system font, blue accent, status dots, themes Auto/Light/Dark, hover effects only on
devices with hover, visible focus, 44 px touch targets, MDI icons. ADR 0015 already
defined a calm visual language for Webcam Manager that is close to it.

## Decision

Webcam Manager follows DESIGN.md. ADR 0015 stays valid as the detailed description;
where they differ, DESIGN.md wins. Implemented:

- Themes Auto/Light/Dark (Settings → Appearance), applied by `theme.js`
  before the first paint; `theme-color` follows the theme.
- All hover rules are inside `@media (hover: hover)`; `:active` gives touch feedback.
- The DESIGN.md token names exist as aliases (`--fw`, `--err`, `--idle`, `--radius-ctl`,
  `--ctl-h`) of the existing tokens.
- Footer: version (admin only, ADR 0033), links to resch.cloud and the repository.

Deviations:

- **Token names:** the stylesheet keeps its own names; the DESIGN.md names are aliases,
  so the existing rules did not have to be rewritten.
- **Destination type colours:** each destination type keeps its own colour (ADR 0015),
  so that types are easy to tell apart in lists.
- **Version in the footer:** only for the admin (ADR 0033).

## Consequences

- New styles use the DESIGN.md token names.
- A new hover effect must go inside the `@media (hover: hover)` block.
