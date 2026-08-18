#!/usr/bin/env bash
set -euo pipefail

svf_home="${1:-${SVF_HOME:-/tmp/SVF}}"
build_dir="${2:-${SVF_BUILD_DIR:-${svf_home}-fm-build}}"
repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)"

if [[ ! -f "$svf_home/CMakeLists.txt" ]]; then
  echo "[svf-mhp] $svf_home does not look like an SVF checkout."
  exit 2
fi
if ! command -v llvm-config >/dev/null 2>&1; then
  echo "[svf-mhp] llvm-config is required."
  exit 2
fi

"$repo_root/tools/svf-mhp/scripts/install_adapter.sh" "$svf_home"

cmake_args=(
  -S "$svf_home"
  -B "$build_dir"
  -DCMAKE_BUILD_TYPE=Release
  -DLLVM_DIR="$(llvm-config --cmakedir)"
  -DSVF_WARN_AS_ERROR=OFF
)
if [[ -n "${Z3_DIR:-}" ]]; then
  cmake_args+=("-DZ3_DIR=$Z3_DIR")
fi

cmake "${cmake_args[@]}"
cmake --build "$build_dir" --target fm-svf-mhp -j"${SVF_BUILD_JOBS:-4}"

echo "[svf-mhp] adapter: $build_dir/bin/fm-svf-mhp"
echo "[svf-mhp] extapi:  $build_dir/lib/extapi.bc"
