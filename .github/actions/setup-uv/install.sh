#!/usr/bin/env bash
# Puts the uv that CI uses in the runner's tool cache, where setup-uv finds it. It downloads
# uv at most twice, each time with a limit, then checks its SHA-256; a wrong hash fails at once.
# release.yml's publish job has no checkout, so it holds a copy of this file, which
# tests/test_workflow_security.py compares with it.
set -euo pipefail

version=0.13.10
sha256=bf65ac1a0af10f92c522d91ac096c7c0a39657647b155577e7836c2cbbb4526c
name=uv-x86_64-unknown-linux-gnu

fail() {
  echo "::error::$1"
  exit 1
}

is_program() {
  [ -f "$1" ] && [ ! -L "$1" ] && [ -x "$1" ]
}

platform=$(uname -sm)
[ "$platform" = "Linux x86_64" ] || fail "this installs uv on Linux x86_64, not on $platform"

cache="$RUNNER_TOOL_CACHE/uv/$version"
mkdir -p "$cache"
# In the tool cache, so moving uv into place is a rename.
work=$(mktemp -d "$cache/.install.XXXXXX")
trap 'rm -rf "$work"' EXIT
archive="$work/$name.tar.gz"

download() {
  rm -f "$archive"
  timeout --kill-after=2 15 curl -q -fsSL --proto '=https' --proto-redir '=https' \
    --connect-timeout 5 -o "$archive" "$1/$version/$name.tar.gz"
}

if ! download https://releases.astral.sh/github/uv/releases/download; then
  echo "::warning::uv download 1 of 2 failed; trying GitHub Releases"
  download https://github.com/astral-sh/uv/releases/download || fail "uv download 2 of 2 failed"
fi

echo "$sha256  $archive" | sha256sum -c - || fail "uv $version's archive has the wrong SHA-256"
tar -xzf "$archive" -C "$work" || fail "uv $version's archive can't be unpacked"
new="$work/$name"
{ is_program "$new/uv" && is_program "$new/uvx"; } || fail "uv $version's archive lacks uv or uvx"
found=$("$new/uv" --version) || fail "uv $version doesn't run"
case "$found" in
  "uv $version" | "uv $version "*) ;;
  *) fail "expected uv $version, not $found" ;;
esac

# setup-uv uses an entry only if its .complete file exists: removed first, made last. An entry
# already there is replaced, since this job didn't check its hash.
entry="$cache/x86_64"
rm -f "$entry.complete"
if [ -e "$entry" ]; then mv "$entry" "$work/old"; fi
mv "$new" "$entry"
touch "$entry.complete"
echo "Installed $found"
