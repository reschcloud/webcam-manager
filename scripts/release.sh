#!/usr/bin/env bash
# Set the version, create an annotated tag and push it.
# The "Release" GitHub Actions workflow creates the GitHub release from
# docs/release-notes/<version>.md and publishes a multi-arch GHCR image.
# Usage: ./scripts/release.sh 0.1.0   (or ./scripts/release.sh v0.1.0)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$APP_DIR"

VERSION="${1#v}"
case "$VERSION" in
    [0-9]*.[0-9]*.[0-9]*) ;;
    *) echo "usage: $0 <major.minor.patch>" >&2; exit 1 ;;
esac
TAG="v$VERSION"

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
