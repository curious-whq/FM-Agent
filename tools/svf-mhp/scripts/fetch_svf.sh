#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
tool_dir="$(cd -- "${script_dir}/.." && pwd)"
source_dir="${SVF_SOURCE_DIR:-${tool_dir}/.deps/SVF}"
svf_commit="${SVF_COMMIT:-ea287cf0040bb82f46b33572b121df39ac104094}"

if [[ -d "${source_dir}/.git" ]]; then
    echo "SVF source already exists: ${source_dir}"
    exit 0
fi
if [[ -e "${source_dir}" ]]; then
    echo "Target exists but is not an SVF git checkout: ${source_dir}" >&2
    exit 2
fi

mkdir -p "$(dirname -- "${source_dir}")"
git clone https://github.com/SVF-tools/SVF.git "${source_dir}"
git -C "${source_dir}" checkout --detach "${svf_commit}"
echo "Fetched SVF ${svf_commit} into ${source_dir}"
