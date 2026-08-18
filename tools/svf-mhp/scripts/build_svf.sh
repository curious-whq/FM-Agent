#!/usr/bin/env bash
set -euo pipefail

svf_home="${1:-${SVF_HOME:-/tmp/SVF}}"
mode="${2:-release}"

if [[ ! -f "$svf_home/build.sh" ]]; then
  echo "[svf-mhp] $svf_home does not look like an SVF checkout."
  echo "[svf-mhp] Run: tools/svf-mhp/scripts/fetch_svf.sh $svf_home"
  exit 2
fi

pushd "$svf_home" >/dev/null
if [[ "$mode" == "debug" ]]; then
  ./build.sh debug
else
  ./build.sh
fi
popd >/dev/null

echo "[svf-mhp] SVF build complete."
find "$svf_home" -type f \( -name mta -o -name fm-svf-mhp \) -perm -111 -print

