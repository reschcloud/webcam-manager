# 0036 – Signed-out dashboard tiles open the lightbox

- Status: accepted
- Date: 2026-12-09

## Context

ADR 0030 put an expand button on each camera tile. Signed-out viewers of the public
dashboard (ADR 0029) cannot open the camera settings, so for them the tile itself did
nothing and the small button was the only way to the large view.

## Decision

- Signed out, the whole tile of a camera with an image is a link to its newest image,
  with the lightbox data; `app.js` opens the lightbox with previous/next instead of
  following the link (without JavaScript the link shows the image). There is no expand
  button.
- Signed in, nothing changes: the tile opens the camera settings, the expand button the
  lightbox.
- The sign-in and sign-out button sits in the right column of the top bar in both
  states.

## Consequences

- Viewers reach the large view with one tap anywhere on the tile.
- Changes the signed-out part of ADR 0030; the rest of it stays valid.
