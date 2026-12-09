#!/bin/sh
# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2
#
# Replaced by setup.sh in 0.7.0. Kept so that an old habit leads to the new way.
cat >&2 <<'MSG'
scripts/install.sh was replaced by setup.sh in Webcam Manager 0.7.0.

New installation (no git needed):
  curl -fsSL https://raw.githubusercontent.com/reschcloud/webcam-manager/main/setup.sh | sh

Installation from a git checkout (0.6 and older): move it once, in the checkout:
  ./scripts/migrate-to-setup.sh

See docs/release-notes/v0.7.0.md.
MSG
exit 1
