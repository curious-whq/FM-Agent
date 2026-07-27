#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
tool_dir="$(cd -- "${script_dir}/.." && pwd)"
source_dir="${SVF_SOURCE_DIR:-${tool_dir}/.deps/SVF}"
build_dir="${SVF_BUILD_DIR:-${tool_dir}/.deps/svf-build}"
install_dir="${SVF_INSTALL_DIR:-${tool_dir}/.deps/install}"
jobs="${JOBS:-2}"

if [[ ! -f "${source_dir}/CMakeLists.txt" ]]; then
    echo "SVF source not found. Run scripts/fetch_svf.sh first." >&2
    exit 2
fi

llvm_dir="${LLVM_DIR:-}"
if [[ -z "${llvm_dir}" ]] && command -v llvm-config >/dev/null 2>&1; then
    llvm_dir="$(llvm-config --cmakedir)"
fi
if [[ -z "${llvm_dir}" ]]; then
    echo "Set LLVM_DIR to the LLVM CMake package directory." >&2
    exit 2
fi

cmake_args=(
    -S "${source_dir}"
    -B "${build_dir}"
    -G Ninja
    -DLLVM_DIR="${llvm_dir}"
    -DCMAKE_BUILD_TYPE=Release
    -DCMAKE_INSTALL_PREFIX="${install_dir}"
    -DBUILD_SHARED_LIBS=ON
    -DSVF_BUILD_TESTS=OFF
)
if [[ -n "${Z3_DIR:-}" ]]; then
    cmake_args+=(-DZ3_DIR="${Z3_DIR}")
fi

cmake "${cmake_args[@]}"
cmake --build "${build_dir}" --target install -j "${jobs}"
echo "Installed SVF into ${install_dir}"
