#!/usr/bin/env bash
# Deprecated compatibility wrapper. Install and update now share scripts/install.sh.
# Usage: ./scripts/update.sh [--ref REF] [--rollback] [--allow-dirty] [--help]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "$SCRIPT_DIR/install.sh" --update "$@"
