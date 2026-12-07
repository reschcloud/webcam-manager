# 0028 – Email and Telegram destinations send at run time; fixed local file names

- Status: accepted
- Date: 2026-12-07
- Changes: [0027](0027-email-and-telegram-destinations.md), [0025](0025-camera-parameter-sets.md)

## Context

In 0027, each capture queued one `latest` transfer for each email or Telegram
destination. On an interval or a schedule, the next run marked all older rows as
superseded. The list "Recent transfers" then showed many superseded rows, and the
queue showed many pending images. Users want a different model: the server keeps the
newest image of each camera, and a run sends that image.

The local file name template of a camera had no use for the user. It only controlled
the layout of the local cache.

## Decision

- The server keeps the newest image of each parameter set
  (`data/preview/<camera>-set<set>.jpg`, set 0 for a camera without sets). The GUI
  preview stays `data/preview/<camera>.jpg` (first active set).
- Each email or Telegram link selects one set (`camera_destinations.message_variant_id`).
  Empty, or a set that is not active, means the first active set.
- "Right after capture": each capture of the first set queues one `message` transfer.
- Interval or schedule: captures queue nothing. At the run time, the worker calls
  `queue.start_message_run`. The setting `destinations.message_image` selects the
  image:
  - `latest`: queue one `message` transfer for each linked camera. It refers to the
    newest good capture. If the destination already got or has this capture in the
    queue, queue nothing.
  - `next`: set `destinations.message_wait_since` to the run time. The first capture of
    each camera after that time queues one `message` transfer and wakes the worker.
- The worker sends the newest image of the set of the queued capture. The caption uses
  the time when the server saved this file. Without a new image since the last run,
  the destination sends nothing (no placeholder, no repeated image). If the file is missing, the worker sends the local file of
  the capture.
- `message` is one of the `LATEST_KINDS`: a newer pending row supersedes an older one
  (only during an outage). The list of transfers on the destination page does not show
  superseded rows.
- Interval workers keep a due time, as schedule workers do. A wake-up does not move the
  next run.
- The migration removes pending and superseded rows of message destinations.
- Local file names are fixed:
  `{camera_slug}/{timestamp:%Y/%m/%d}/{timestamp:%H%M%S}.jpg`, with
  `{variant_slug}/` after the camera folder for a parameter set. The columns
  `cameras.local_filename_template` and `camera_variants.local_filename_template` are
  removed.

## Consequences

- The queue and the transfer list of a message destination show only images that the
  destination sends.
- If a camera has no new image since the last run, `latest` sends nothing.
- In `next` mode, a camera without a capture before the next run time sends nothing for
  that run.
- Existing local files keep their old paths. The database stores each path.
- The data folder contains one more image file for each parameter set.

## Alternatives

- Keep per-capture rows and only hide superseded rows: the queue still grows during
  each interval.
- A separate "latest image" table: more schema for the same data as the preview file.
