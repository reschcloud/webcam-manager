# Architecture decision records

Decisions behind Webcam Manager with their reasons. Format and rules: see
[template.md](template.md) and AGENTS.md ("Architecture decisions"). Accepted ADRs are not
rewritten; a changed decision gets a new ADR that supersedes the old one.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-record-architecture-decisions.md) | Record architecture decisions | accepted |
| [0002](0002-python-fastapi-server-rendered-ui.md) | Python, FastAPI and a server-rendered UI | accepted |
| [0003](0003-sqlite-and-single-instance-deployment.md) | SQLite and single-instance deployment | accepted |
| [0004](0004-in-process-scheduler-single-worker.md) | In-process scheduler with a single worker | accepted |
| [0005](0005-camera-fetch-auth-and-image-handling.md) | Camera fetching, authentication and image handling | accepted |
| [0006](0006-persistent-transfer-queue-and-batching.md) | Persistent transfer queue and batched uploads | accepted (runs and archive order changed by 0042) |
| [0007](0007-transfer-protocols-and-atomic-writes.md) | Transfer protocols and atomic writes | accepted |
| [0008](0008-failure-detection-fallback-and-notifications.md) | Failure detection, fallback images and notifications | accepted (outage and stale detection changed by 0043) |
| [0009](0009-secrets-and-admin-authentication.md) | Secrets and admin authentication | accepted (sign-in and public dashboard changed by ADR 0029) |
| [0010](0010-tls-modes-and-reverse-proxy.md) | TLS modes and reverse proxy | accepted |
| [0011](0011-time-slots-timezones-and-templates.md) | Time slots, timezones and filename templates | accepted |
| [0012](0012-local-cache-retention-and-stats-rollups.md) | Local cache, retention and statistics rollups | accepted |
| [0013](0013-install-update-releases-and-migrations.md) | Install, update, releases and migrations | superseded by 0032 |
| [0014](0014-testing-and-ci.md) | Testing and CI | accepted |
| [0015](0015-calm-dashboard-visual-language.md) | Calm dashboard visual language aligned with microvms-acap | accepted |
| [0016](0016-release-tags-and-ghcr-images.md) | Release tags, GitHub releases and GHCR images | superseded by 0031 |
| [0017](0017-agpl-3-0-only-license.md) | AGPL-3.0-only license | superseded by 0020 |
| [0018](0018-security-and-recovery-hardening.md) | Security and recovery hardening pass | accepted |
| [0019](0019-vendor-snapshot-url-presets.md) | Vendor snapshot URL presets | accepted |
| [0020](0020-eupl-1-2-license.md) | EUPL-1.2 license | accepted |
| [0021](0021-cameras-without-destinations.md) | Cameras without destinations | accepted |
| [0022](0022-pull-prebuilt-images-from-ghcr.md) | Pull prebuilt images from GHCR | superseded by 0032 |
| [0023](0023-simplified-camera-form.md) | Simplified camera form and safe preview | accepted |
| [0024](0024-ssh-host-key-first-use-pinning.md) | SSH host keys pin on first use | accepted |
| [0025](0025-camera-parameter-sets.md) | Camera parameter sets | accepted |
| [0026](0026-audit-hardening.md) | Hardening after the security, stability and UX audit | accepted |
| [0027](0027-email-and-telegram-destinations.md) | Email and Telegram destinations | accepted |
| [0028](0028-message-destinations-send-at-run-time.md) | Email and Telegram destinations send at run time; fixed local file names | accepted |
| [0029](0029-public-dashboard-and-password-only-sign-in.md) | Public dashboard and password-only sign-in | accepted (password-only sign-in changed by ADR 0040, restored by ADR 0045) |
| [0030](0030-dashboard-lightbox-and-update-check.md) | Dashboard lightbox and release update check | accepted (update check superseded by 0033, signed-out tiles changed by 0036) |
| [0031](0031-follow-project-standard-1-0.md) | Follow the reschcloud project standard 1.0 | accepted |
| [0032](0032-install-and-update-with-setup-sh.md) | Install and update with setup.sh | accepted |
| [0033](0033-update-check.md) | Update check following the project standard | accepted |
| [0034](0034-german-and-english-gui.md) | German and English GUI | accepted |
| [0035](0035-design-principles.md) | Follow the shared design principles | accepted |
| [0036](0036-signed-out-tiles-open-lightbox.md) | Signed-out dashboard tiles open the lightbox | accepted |
| [0037](0037-admin-password-in-plain-text.md) | The GUI password is a plain-text value in .env | accepted |
| [0038](0038-sign-in-shows-the-admin-user-name.md) | The sign-in form shows the user name admin | superseded by 0040 |
| [0039](0039-stay-signed-in.md) | "Stay signed in" extends the sign-in with a separate cookie | accepted |
| [0040](0040-configurable-admin-user-name.md) | The admin user name is configurable via WCM_ADMIN_USER | superseded by 0045 |
| [0041](0041-sign-in-does-not-prefill-the-user-name.md) | The sign-in form does not prefill the user name | superseded by 0045 |
| [0042](0042-complete-runs-and-order-per-parameter-set.md) | Runs are completed; archive order per parameter set | accepted |
| [0043](0043-one-outage-until-the-reported-recovery.md) | One outage lasts until its reported recovery; unchanged images per set | accepted |
| [0044](0044-tested-python-version-of-the-image.md) | The Python version of the image is the tested one | accepted |
| [0045](0045-password-only-sign-in-like-pishow.md) | Password-only sign-in with the form of pishow | accepted |
| [0046](0046-passkeys-in-addition-to-the-password.md) | Passkeys in addition to the password | accepted |
