#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
tool_dir="$(cd -- "${script_dir}/.." && pwd)"
install_dir="${SVF_INSTALL_DIR:-${tool_dir}/.deps/install}"
build_dir="${MHP_ADAPTER_BUILD_DIR:-${tool_dir}/.deps/adapter-build}"
jobs="${JOBS:-2}"
svf_dir="${SVF_DIR:-${install_dir}/lib/cmake/SVF}"

llvm_dir="${LLVM_DIR:-}"
if [[ -z "${llvm_dir}" ]] && command -v llvm-config >/dev/null 2>&1; then
    llvm_dir="$(llvm-config --cmakedir)"
fi
if [[ -z "${llvm_dir}" ]]; then
    echo "Set LLVM_DIR to the LLVM CMake package directory." >&2
    exit 2
fi
if [[ ! -f "${svf_dir}/SVFConfig.cmake" ]]; then
    echo "SVF installation not found. Run scripts/build_svf.sh first." >&2
    exit 2
fi

cmake -S "${tool_dir}/adapter" -B "${build_dir}" -G Ninja \
    -DSVF_DIR="${svf_dir}" \
    -DLLVM_DIR="${llvm_dir}" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="${install_dir}"
cmake --build "${build_dir}" -j "${jobs}"
cmake --install "${build_dir}"
echo "Installed ${install_dir}/bin/fm-function-mhp"
