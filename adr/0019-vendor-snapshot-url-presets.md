# 0019 – Vendor snapshot URL presets

- Status: accepted
- Date: 2026-11-28

## Context

Users often do not know the exact still-image URL of their camera. Vendors use
different paths, channel numbering and authentication. Axis additionally exposes
resolution and compression per snapshot; other vendors often do not, and inventing
those parameters would produce URLs that silently return default images.

## Decision

Add an **Example URLs** card to the camera form with one-click presets for Axis,
Hikvision, Reolink, Dahua, Amcrest and Uniview.

- **Axis:** `/axis-cgi/jpg/image.cgi` with `resolution=WxH` and
  `compression=0..100`; Digest over HTTP, Basic over HTTPS.
- **Hikvision:** `/ISAPI/Streaming/channels/101/picture` with optional
  `videoResolutionWidth/Height`; no quality parameter; Digest.
- **Reolink:** `/cgi-bin/api.cgi?cmd=Snap&channel=0&rs=<random>`; no resize/quality
  parameter; Basic auth (most firmware) or documented query credentials.
- **Dahua/Amcrest:** `/cgi-bin/snapshot.cgi?channel=1`; no per-request size/quality;
  Digest.
- **Uniview:** `/LAPI/V1.0/Channels/1/Media/Video/Streams/0/Snapshot`; no per-request
  size/quality; Digest.

The UI keeps an existing scheme/host when possible, replaces `CAMERA-IP` on a new
camera, asks before overwriting an edited URL, selects the usual auth mode, and enables
the resolution / Axis-compression controls only for vendors that document them. The
README documents the caveats and source links.

## Consequences

- Users get working starting points without guessing paths.
- The UI is honest about unsupported parameters instead of adding query values that
  cameras ignore.
- Axis compression is explicitly labelled as compression, not quality: higher values
  mean smaller and lower-quality images.
- Hikvision resolution remains best-effort; NVR/DVR firmware may ignore it.
- Reolink/Dahua/Amcrest/Uniview snapshots depend on the device's stream/snapshot
  settings.
- Presets are examples, not model databases; firmware differences still require
  editing.

## Alternatives

- Include width/height/quality for every vendor: rejected, mostly ignored by devices.
- Hard-code per-model URLs: too many variants and firmware differences.
- Only link to documentation: slower and error-prone for users.
