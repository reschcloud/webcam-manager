#!/usr/bin/env bash
# Set the version, create an annotated tag and push it.
# The "Release" GitHub Actions workflow creates the GitHub release from
# docs/release-notes/<version>.md and publishes a multi-arch GHCR image.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

usage() {
    cat <<'EOF'
Usage: ./scripts/release.sh <major.minor.patch> [options]

Set the version in app/__init__.py and pyproject.toml, commit if needed, create
an annotated tag and push it. Requires a clean worktree and an existing English
docs/release-notes/<version>.md.

Options:
  -h, --help       Show this help and exit

Example:
  ./scripts/release.sh 0.1.5
EOF
}

VERSION=""
while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --) shift; break ;;
        -*) echo "error: unknown option: $1 (try --help)" >&2; exit 1 ;;
        *)
            [ -z "$VERSION" ] || { echo "error: unexpected argument: $1 (try --help)" >&2; exit 1; }
            VERSION="$1"; shift ;;
    esac
done
[ $# -eq 0 ] || { echo "error: unexpected argument: $1 (try --help)" >&2; exit 1; }
[ -n "$VERSION" ] || { echo "error: version is required (try --help)" >&2; exit 1; }

VERSION="${VERSION#v}"
case "$VERSION" in
    [0-9]*.[0-9]*.[0-9]*) ;;
    *) echo "usage: $0 <major.minor.patch>" >&2; exit 1 ;;
esac
TAG="v$VERSION"

cd "$APP_DIR"

[ -z "$(git status --porcelain)" ] || {
    echo "error: working tree is not clean" >&2
    exit 1
}
[ -f "docs/release-notes/$VERSION.md" ] || {
    echo "error: docs/release-notes/$VERSION.md is missing" >&2
    exit 1
}
if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
    echo "error: tag $TAG already exists" >&2
    exit 1
fi

python3 - "$VERSION" <<'PY'
from pathlib import Path
import re
import sys

version = sys.argv[1]
init = Path("app/__init__.py")
text = init.read_text()
init.write_text(re.sub(r'__version__ = "[^"]+"', f'__version__ = "{version}"', text, count=1))

project = Path("pyproject.toml")
text = project.read_text()
project.write_text(
    re.sub(r'(?m)^version = "[^"]+"', f'version = "{version}"', text, count=1)
)
PY

if ! git diff --quiet -- app/__init__.py pyproject.toml; then
    git add app/__init__.py pyproject.toml
    git commit -m "Release $VERSION"
fi

git tag -a "$TAG" -m "Webcam Manager $TAG"
git push origin HEAD "$TAG"

echo
echo "Pushed $TAG."
echo "GitHub Actions will create the release and the container image."
