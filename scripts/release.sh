#!/bin/sh
# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2
#
# Create a release:  ./scripts/release.sh X.Y.Z
#
# Checks that the tree is clean and on main, that docs/release-notes/vX.Y.Z.md exists with
# an "## Upgrade notes" section, sets the version in the code (set_version below), commits
# "Release vX.Y.Z", creates the tag and pushes after confirmation. The tag starts
# .github/workflows/release.yml.
set -eu

die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- app-specific
# Write the new version into every place the app reads it from.
set_version() {  # $1: X.Y.Z
  sed -i "s/^__version__ = \".*\"/__version__ = \"$1\"/" app/__init__.py
  sed -i "s/^version = \".*\"/version = \"$1\"/" pyproject.toml
}
VERSION_FILES="app/__init__.py pyproject.toml"
ANNOTATED_TAG=yes   # "no" if the app reads its version from lightweight tags in .git/refs/tags
# ---------------------------------------------------------------- end

[ $# -eq 1 ] || die "usage: $0 X.Y.Z"
version="${1#v}"
printf '%s' "$version" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$' || die "not a version: $1"
tag="v$version"
notes="docs/release-notes/$tag.md"

cd "$(git rev-parse --show-toplevel)"
[ "$(git rev-parse --abbrev-ref HEAD)" = main ] || die "not on main"
[ -z "$(git status --porcelain --untracked-files=no -- . ":!$notes")" ] || die "working tree has uncommitted changes"
git fetch --quiet --tags origin
git rev-parse -q --verify "refs/tags/$tag" >/dev/null && die "tag $tag exists already"
[ "$(git rev-list --count HEAD..origin/main)" -eq 0 ] || die "main is behind origin/main – pull first"

[ -f "$notes" ] || die "$notes is missing (template: docs/release-notes/vX.Y.Z.md.template)"
grep -Eq '^## (Upgrade notes|Beim Update beachten)' "$notes" || die "$notes has no '## Upgrade notes' section"
grep -q '{{' "$notes" && die "$notes still contains placeholders"

last=$(git tag --list 'v[0-9]*.[0-9]*.[0-9]*' --sort=-v:refname | head -n 1)
printf 'Release %s (previous: %s)\n\n' "$tag" "${last:-none}"
sed -n '/^## \(Upgrade notes\|Beim Update beachten\)/,$p' "$notes" | sed '/^<!--/,/-->/d'
printf '\nCommit, tag and push %s? [y/N] ' "$tag"
read -r answer </dev/tty
case "$answer" in [yY]*) ;; *) echo "aborted"; exit 1 ;; esac

set_version "$version"
if [ -f setup.sh ]; then  # fallback when GitHub cannot be asked
  sed -i "s/^FALLBACK_VERSION=\"[^\"]*\"/FALLBACK_VERSION=\"$version\"/" setup.sh
  VERSION_FILES="$VERSION_FILES setup.sh"
fi
# shellcheck disable=SC2086  # VERSION_FILES is a list
git add $VERSION_FILES "$notes"
git commit -m "Release $tag"
if [ "$ANNOTATED_TAG" = yes ]; then git tag -a "$tag" -m "Release $tag"; else git tag "$tag"; fi
git push origin main "$tag"
printf '\nPushed %s. The release workflow builds and publishes it:\n' "$tag"
printf '  https://github.com/reschcloud/webcam-manager/actions\n'
