# 0027 – Email and Telegram destinations

- Status: accepted
- Date: 2026-12-04
- Changed by: [0028](0028-message-destinations-send-at-run-time.md) (send at run time)

## Context

Some users want camera images delivered to people rather than to a file server: a
periodic picture by email or in a Telegram chat. Webcam Manager already talks to SMTP
and the Telegram Bot API for notifications, and has a persistent upload queue with
retries, expiry, batching and destination health.

## Decision

- `email` and `telegram` are additional destination protocols. A message client
  implements the same interface as the file clients, so queue, batching, retries,
  expiry, offline detection, statistics and "Save and test" are shared.
- Server access comes from the notification settings (SMTP server, bot token). A
  destination stores only `recipients`; empty means the notification recipients. The
  notification on/off switches do not apply to destinations. Saving a message
  destination clears any file-server credentials and pinned host key on it.
- Only the newest image is sent: each capture queues one `latest` transfer per camera
  with `remote_path = camera-<id>`, so an unsent image is superseded by a newer one and
  nothing is caught up after an outage. Pacing comes from the destination's upload
  mode; new message destinations default to an hourly interval.
- Only the first enabled parameter set is sent (the same set as the preview and
  "Capture now"). Fallback images are not sent; outages are reported by notifications.
- One SMTP session per batch; one email per image with the image attached. Telegram
  uses `sendPhoto` (`sendDocument` above 10 MB) per chat. HTTP 400/401/403/404 from
  Telegram are permanent errors; the bot token is redacted from every error text.

## Consequences

- No new credentials to manage; changing the notification server changes the
  destinations too.
- With several chats, a partly failed send is retried for all chats, so a chat can get
  a duplicate.
- Per-camera file templates do not apply; the camera form shows a short note instead.

## Alternatives

- Separate SMTP server/bot per destination: more flexible, but duplicates secrets and
  settings most installations share.
- Send every image (archive semantics): floods inboxes for cameras capturing every few
  minutes.
