#!/bin/sh
# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2
#
# GitHub settings every reschcloud repository must have (STANDARD.md, section 7).
# They are repository settings, not files, so they are switched on through the API:
#
#   ./scripts/github-settings.sh           switch on and show the result
#   ./scripts/github-settings.sh --check   only check; exit status 1 if something is off
#
# - Dependabot alerts (vulnerability alerts for the dependency graph)
# - Dependabot security updates (pull requests that fix vulnerable dependencies)
# Needs the GitHub CLI (gh), signed in with admin rights on the repository.
set -eu

die() { printf 'error: %s\n' "$*" >&2; exit 1; }
command -v gh >/dev/null 2>&1 || die "GitHub CLI 'gh' is missing (https://cli.github.com/)"
REPO=$(gh repo view --json nameWithOwner -q .nameWithOwner) || die "not a GitHub repository (or not signed in: gh auth login)"
CHECK=""
[ "${1:-}" = --check ] && CHECK=1

alerts_on() { gh api -X GET "repos/$REPO/vulnerability-alerts" >/dev/null 2>&1; }  # 204 = on, 404 = off
fixes_on() { [ "$(gh api "repos/$REPO/automated-security-fixes" -q .enabled 2>/dev/null)" = true ]; }

if [ -z "$CHECK" ]; then
  gh api -X PUT "repos/$REPO/vulnerability-alerts" >/dev/null || die "could not switch on Dependabot alerts"
  gh api -X PUT "repos/$REPO/automated-security-fixes" >/dev/null || die "could not switch on Dependabot security updates"
fi

status=0
if alerts_on; then echo "✓ Dependabot alerts: on"; else echo "✗ Dependabot alerts: off"; status=1; fi
if fixes_on; then echo "✓ Dependabot security updates: on"; else echo "✗ Dependabot security updates: off"; status=1; fi
[ "$status" -eq 0 ] || echo "  Switch on: ./scripts/github-settings.sh (or Settings → Code security on GitHub)"
exit "$status"
