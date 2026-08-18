#!/usr/bin/env bash
set -euo pipefail

svf_home="${1:-${SVF_HOME:-/tmp/SVF}}"
repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)"
adapter_src="$repo_root/tools/svf-mhp/src/fm_svf_mhp.cpp"
tools_cmake="$svf_home/svf-llvm/tools/CMakeLists.txt"
tool_dir="$svf_home/svf-llvm/tools/FMAgentMHP"

if [[ ! -f "$adapter_src" ]]; then
  echo "[svf-mhp] Missing adapter source: $adapter_src"
  exit 2
fi
if [[ ! -f "$tools_cmake" ]]; then
  echo "[svf-mhp] $svf_home does not look like an SVF checkout."
  exit 2
fi

mkdir -p "$tool_dir"
cp "$adapter_src" "$tool_dir/fm_svf_mhp.cpp"
cat > "$tool_dir/CMakeLists.txt" <<'EOF'
add_llvm_executable(fm-svf-mhp fm_svf_mhp.cpp)
target_link_libraries(fm-svf-mhp PUBLIC ${llvm_libs} SvfLLVM)
EOF

if ! grep -q "add_subdirectory(FMAgentMHP)" "$tools_cmake"; then
  cp "$tools_cmake" "$tools_cmake.fm-agent.bak"
  python3 - "$tools_cmake" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
text = path.read_text()
text = text.replace("add_subdirectory(MTA)\n", "add_subdirectory(MTA)\nadd_subdirectory(FMAgentMHP)\n")
text = text.replace("    mta\n", "    mta\n    fm-svf-mhp\n")
path.write_text(text)
PY
fi

echo "[svf-mhp] Installed fm-svf-mhp adapter into $tool_dir"
echo "[svf-mhp] Rebuild SVF with: tools/svf-mhp/scripts/build_svf.sh $svf_home"
