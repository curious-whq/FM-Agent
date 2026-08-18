#!/usr/bin/env bash
set -euo pipefail

dest="${1:-/tmp/SVF}"
repo="${SVF_REPO:-https://github.com/SVF-tools/SVF.git}"
commit="${SVF_COMMIT:-b086369004d81280a1d7ffded5c64ec5b840b649}"

if [[ -d "$dest/.git" ]]; then
  echo "[svf-mhp] SVF already exists at $dest"
  actual="$(git -C "$dest" rev-parse HEAD)"
  if [[ "$actual" != "$commit" ]]; then
    echo "[svf-mhp] Expected $commit but found $actual; use a fresh destination."
    exit 2
  fi
  git -C "$dest" rev-parse --short HEAD
  exit 0
fi

mkdir -p "$(dirname "$dest")"
git clone "$repo" "$dest"
git -C "$dest" checkout --detach "$commit"
git -C "$dest" rev-parse --short HEAD
