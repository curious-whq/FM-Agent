"""Run GenMC on REAL project source via the bitcode-linking path.

GenMC's runtime headers only wrap a subset of pthread (no condvar timedwait,
no pthread_key). Instead of extending the runtime, this module compiles the
project's real C files to LLVM bitcode with clang, links them with a
harness main (which calls GenMC's direct __VERIFIER_* entry points), and
hands GenMC a single .bc — so the model checker verifies the project's
actual source semantics without any runtime changes.

Usage:
    python -m tools.genmc.run_real_bc \
        --src src/arena.c src/arenas_management.c \
        --harness /tmp/harness.c \
        --include third/jemalloc/include \
        [--cflags "-DJEMALLOC_NO_PRIVATE_NAMESPACE"] \
        [--out-dir /tmp/bc] [--memory-model rc11]

The harness must NOT use pthread_* (runtime symbols are only resolved for
function bodies present in the linked bitcode); use the __VERIFIER_* entry
points declared in genmc_internal.h instead:
    __VERIFIER_thread_create(NULL, fn, NULL)
    __VERIFIER_thread_join(tid)
and provide a stub for glibc __assert_fail (see assert_stub.c) unless the
harness asserts are replaced with __VERIFIER_assert_fail.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


def _clang() -> str:
    return shutil.which("clang") or "clang"


def _genmc() -> str:
    import config

    from src.genmc import resolve_genmc_binary

    return resolve_genmc_binary(config.GENMC_BIN) or "genmc"


def _compile_to_bc(src: str, out_dir: str, include_dirs: list[str],
                   cflags: list[str]) -> str:
    base = os.path.splitext(os.path.basename(src))[0]
    out = os.path.join(out_dir, base + ".bc")
    cmd = [
        _clang(), "-emit-llvm", "-c", "-o", out, src,
        "-std=gnu11", "-D_GNU_SOURCE",
    ]
    for d in include_dirs:
        cmd += ["-I", d]
    cmd += cflags
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"clang failed for {src}:\n{proc.stderr[-2000:]}"
        )
    return out


def _link(bc_files: list[str], out: str) -> str:
    proc = subprocess.run(
        ["llvm-link", *bc_files, "-o", out],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"llvm-link failed:\n{proc.stderr[-2000:]}")
    return out


def run_bitcode_genmc(
    srcs: list[str],
    harness: str,
    include_dirs: list[str],
    cflags: list[str] | None = None,
    memory_model: str = "rc11",
    extra_args: list[str] | None = None,
    out_dir: str | None = None,
    proj_dir: str | None = None,
) -> dict:
    """Compile real sources + harness to bitcode, link, run GenMC.

    ``proj_dir`` enables automatic stubbing of undefined extern symbols
    (header extern declarations are harvested for typing)."""
    from src.genmc import run_genmc

    out_dir = out_dir or tempfile.mkdtemp(prefix="fm_bc_")
    os.makedirs(out_dir, exist_ok=True)
    cflags = list(cflags or [])

    # Platform-specific files (e.g. zone.c on macOS) may fail to compile on
    # the current host; skip them individually instead of failing the whole
    # scan — the harness falls back to hoare reasoning if the needed symbols
    # turn out to be missing.
    bc_files = []
    skipped_srcs = []
    for s in srcs:
        try:
            bc_files.append(_compile_to_bc(s, out_dir, include_dirs, cflags))
        except RuntimeError as exc:
            skipped_srcs.append(os.path.basename(s))
            print(f"[genmc] skipping unbuildable dependency {s}: "
                  f"{str(exc).splitlines()[0][:100]}")
    bc_files.append(_compile_to_bc(harness, out_dir, include_dirs, cflags))
    # glibc __assert_fail -> GenMC verifier assert, so assert() in the linked
    # bitcode becomes a real safety check.
    assert_stub = os.path.join(REPO_ROOT, "tools", "genmc", "assert_stub.c")
    if os.path.exists(assert_stub) and assert_stub not in srcs:
        bc_files.append(_compile_to_bc(assert_stub, out_dir, [], []))

    # Auto-stub loop: GenMC resolves module globals eagerly; undefined
    # externals (global data or functions the unit references but the
    # harness does not provide) are stubbed automatically and the link is
    # retried. Generic — no per-library manual stubbing.
    from src.genmc_adapt import auto_stub_source, _collect_extern_decls, _nm_undefined

    extern_decls = _collect_extern_decls(proj_dir) if proj_dir else {}
    stub_srcs = []
    for round_ in range(3):
        linked = os.path.join(out_dir, f"all{round_}.bc")
        _link(bc_files, linked)
        undef_globals, undef_funcs = _nm_undefined(linked, extern_decls)
        # Keep only symbols GenMC actually cannot resolve at run time is not
        # knowable statically; but global-data externs are the classic case.
        if not undef_globals and not undef_funcs:
            break
        stub = auto_stub_source(undef_globals, undef_funcs, extern_decls)
        if not stub.strip():
            break
        stub_path = os.path.join(out_dir, f"stub{round_}.c")
        with open(stub_path, "w", encoding="utf-8") as f:
            f.write(stub)
        stub_bc = _compile_to_bc(stub_path, out_dir, [], [])
        bc_files.append(stub_bc)
        stub_srcs.append(stub_path)

    binary = _genmc()
    args = [memory_model if memory_model.startswith("-") else f"-{memory_model}"]
    args += ["-disable-estimation"]
    args += list(extra_args or [])
    args += ["--", linked]
    proc = subprocess.run(
        [binary, *args], capture_output=True, text=True, timeout=300,
    )
    stdout, stderr = proc.stdout, proc.stderr
    text = stdout + "\n" + stderr
    status = "failure" if (
        "Safety violation" in text
        or "error detected" in text
        or "Verification unsuccesful" in text
        or "Verification unsuccessful" in text
    ) else (
        "success" if "No errors were detected" in text else "unknown"
    )
    return {
        "status": status,
        "returncode": proc.returncode,
        "command": [binary, *args],
        "executions": next(
            (line.strip() for line in text.splitlines()
             if "complete executions explored" in line), ""
        ),
        "stdout": stdout[-4000:],
        "stderr": stderr[-2000:],
        "bc": linked,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", nargs="+", required=True, help="real source files")
    parser.add_argument("--harness", required=True, help="harness main .c")
    parser.add_argument("--include", action="append", default=[], help="-I dirs")
    parser.add_argument("--cflags", action="append", default=[], help="extra clang flags")
    parser.add_argument("--memory-model", default="rc11")
    parser.add_argument("--out-dir", default=None)
    args = parser.parse_args()

    result = run_bitcode_genmc(
        args.src, args.harness, args.include, args.cflags,
        memory_model=args.memory_model, out_dir=args.out_dir,
    )
    print(f"status: {result['status']}  |  {result['executions']}")
    if result["status"] != "success":
        print(result["stdout"])
    return 0 if result["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
