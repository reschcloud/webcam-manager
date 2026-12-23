# 0042 – Runs are completed; archive order per parameter set

- Status: accepted
- Date: 2026-12-23
- Changes: [0006](0006-persistent-transfer-queue-and-batching.md),
  [0018](0018-security-and-recovery-hardening.md)

## Context

A review of 0.8.3 found two ways in which images of working cameras were lost:

- A run of an interval or schedule destination sent at most five batches (250 images) and
  then waited for the next run. Retries waited as well: the backoff of 30 s had no effect.
  With a daily schedule and the default maximum age of 24 h, the rest expired. One short
  outage at the run time could lose the images of a day.
- Archives were delivered in order for the whole destination. One camera whose folder the
  server refuses blocked the archives of all other cameras for hours for each image.

Long outages also made one event and notification for each expired image.

## Decision

- A run continues until nothing is due. The upload slot is released between two batches.
- Failed transfers of a run are tried again at their backoff time. A retry sends only
  transfers created before the start of the run, plus the newest file of each "latest" path
  that the run did not deliver. Newer archives wait for the next run. After a restart, the
  worker continues an interrupted run.
- The archive order holds for each parameter set of a camera. A failed archive blocks only
  newer archives of the same set.
- When a connection is lost, the remaining files of the batch are not attempted with it.
  They keep their attempts and get a new connection.
- Expired images make at most one event in 24 hours for each destination. The recovery event
  gives the number of the images that expired after that event.
- A permanent error of the server (for example an unknown chat) counts as a failure of the
  destination.
- Saving a destination warns when the time between two runs reaches the maximum age.

## Consequences

- Schedule destinations can send for some time after their run time, until the queue of the
  run is empty.
- Archives of different cameras can arrive in a different order than their capture times.
  File names contain the slot, so consumers do not depend on the order.
- `destinations.expired_count` and `expired_reported_at` are new columns.

## Alternatives considered

- **Order for each remote folder** – the same result in most setups, but it depends on
  templates that change over time.
- **No order at all** – consumers that process new files would see gaps that fill later.
- **Treat FTP 550/553 as permanent** – the reason is often temporary (quota, permissions
  that an operator corrects), so the images would be lost for no reason.
