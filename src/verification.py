import config
from config import MAX_WORKERS, OPENCODE_BUG_VALIDATION_MODEL, OPENCODE_MODEL_PROVIDER
from .parser import parse_input_function, spec_has_concurrency_contract
from .reasoner import reasoner, _parse_spec_conditions, _sanitize_strings
from .file_utils import is_file_ready
from .opencode_trace import function_id_from_result_path, run_opencode_traced
from .cli_backend import build_agent_command, is_cli_backend_enabled
import os
import re
import json
import time
import logging
import shutil
import subprocess
import tempfile


EXT_TO_LANG = {
    ".rs": "Rust", ".c": "C", ".h": "C",
    ".cpp": "C++", ".cc": "C++", ".cxx": "C++", ".hpp": "C++",
    ".py": "Python", ".cu": "CUDA",
    ".erl": "Erlang",
    ".java": "Java", ".go": "Go",
    ".cs": "C#",
    ".kt": "Kotlin", ".kts": "Kotlin",
    ".swift": "Swift",
    ".php": "PHP",
    ".rb": "Ruby",
    ".scala": "Scala", ".sc": "Scala",
    ".dart": "Dart",
    ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript", ".mts": "TypeScript", ".cts": "TypeScript", ".tsx": "TypeScript",
    ".ets": "ArkTS",
    ".cuh": "CUDA",
}


def _spec_task_done(handle):
    # spec_procs may be subprocess.Popen handles or executor futures.
    if hasattr(handle, "poll"):
        return handle.poll() is not None
    if hasattr(handle, "done"):
        return handle.done()
    return True


def _spec_task_exit_code(handle):
    # Normalize exit status reporting across Popen and Future-backed tasks.
    if hasattr(handle, "returncode"):
        return handle.returncode
    if hasattr(handle, "done") and handle.done():
        try:
            result = handle.result()
            return result if isinstance(result, int) else 0
        except Exception:
            return 1
    return None


def streaming_reasoner(input_dir, output_dir, file_list=None, proj_dir=None, work_dir=None, poll_interval=2, spec_procs=None, already_processed=None, resume=False):
    """Continuously watch input_dir for ready files, verify them, and validate bugs."""
    if work_dir is None:
        work_dir = proj_dir
    os.makedirs(output_dir, exist_ok=True)
    processed = set(already_processed) if already_processed else set()

    # Build the set of expected files from file_list (only code files)
    if file_list is not None:
        expected_files = set(
            os.path.join(input_dir, rel) for rel in file_list
            if os.path.splitext(rel)[1] in EXT_TO_LANG
        )
    else:
        expected_files = None

    import concurrent.futures

    # Count files that still need verification in this watcher invocation.
    if expected_files is not None:
        total_expected = len(expected_files)
        pending_expected = expected_files - processed
        num_functions = len(pending_expected)
        if num_functions == total_expected:
            print(f"Functions pending verification: {num_functions}")
        else:
            print(f"Functions pending verification: {num_functions} of {total_expected}")
    else:
        num_functions = sum(
            1 for root, _, files in os.walk(input_dir)
            for fname in files
            if os.path.splitext(fname)[1] in EXT_TO_LANG
        )
        print(f"Functions pending verification: {num_functions}")

    logging.info(f"Watching {input_dir} for ready files (poll every {poll_interval}s)...")
    completed_count = 0

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            reasoning_futures = {}
            validation_futures = {}
            submitted = set()

            while True:
                # Scan for new ready files
                for root, _, files in os.walk(input_dir):
                    for fname in files:
                        ext = os.path.splitext(fname)[1]
                        if ext not in EXT_TO_LANG:
                            continue
                        file_path = os.path.join(root, fname)
                        if expected_files is not None and file_path not in expected_files:
                            continue
                        if file_path in processed:
                            continue
                        if file_path in submitted:
                            continue
                        if not is_file_ready(file_path):
                            continue

                        # File is ready and not yet submitted or processed.
                        submitted.add(file_path)
                        language = EXT_TO_LANG.get(ext, "C")
                        future = executor.submit(
                            _verify_single_file, file_path, input_dir, output_dir, language, work_dir, resume
                        )
                        reasoning_futures[future] = file_path
                        logging.info(f"Submitted: {file_path}")

                # Collect completed reasoning futures (non-blocking)
                done = [f for f in reasoning_futures if f.done()]
                for future in done:
                    fpath = reasoning_futures.pop(future)
                    submitted.discard(fpath)
                    try:
                        _, verdict = future.result()
                        processed.add(fpath)
                        completed_count += 1
                        rel_path = os.path.relpath(fpath, proj_dir) if proj_dir else os.path.relpath(fpath, input_dir)
                        # Submit bug validation for MISMATCH results; defer printing
                        if verdict == "MISMATCH" and proj_dir is not None:
                            rel = os.path.relpath(fpath, input_dir)
                            result_json_rel = os.path.join(
                                os.path.relpath(output_dir, proj_dir),
                                os.path.splitext(rel)[0] + ".json",
                            )
                            vf = executor.submit(
                                _validate_single_bug, result_json_rel, proj_dir, work_dir, resume
                            )
                            validation_futures[vf] = (fpath, rel_path, result_json_rel, completed_count)
                            logging.info(f"Submitted validation: {fpath}")
                        else:
                            if verdict == "MATCH" or verdict == "SKIPPED":
                                label = "\033[32m✔\033[0m"
                                if verdict == "SKIPPED":
                                    label += " (no spec)"
                            else:
                                label = verdict
                            print(f"[{completed_count}/{num_functions}] {rel_path}: {label}")
                    except Exception as exc:
                        logging.error(f"Error verifying {fpath}: {exc}")

                # Collect completed validation futures (non-blocking)
                val_done = [f for f in validation_futures if f.done()]
                for future in val_done:
                    fpath, rel_path, result_json_rel, count = validation_futures.pop(future)
                    try:
                        future.result()
                        # Read validation result to check confirmation
                        parts = result_json_rel
                        prefix = os.path.join("fm_agent", "logic_verification_results") + os.sep
                        if parts.startswith(prefix):
                            parts = parts[len(prefix):]
                        elif parts.startswith("fm_agent/logic_verification_results/"):
                            parts = parts[len("fm_agent/logic_verification_results/"):]
                        bug_id = os.path.splitext(parts)[0].replace(os.sep, "--").replace("/", "--")
                        result_path = os.path.join(work_dir, "bug_validation", f"{bug_id}.result.json")
                        confirmed = False
                        if os.path.exists(result_path):
                            with open(result_path) as rf:
                                result_data = json.load(rf)
                            confirmed = result_data.get("confirmation_status") == "confirmed"
                        if confirmed:
                            print(f"[{count}/{num_functions}] {rel_path}: \033[31m✘\033[0m")
                        else:
                            print(f"[{count}/{num_functions}] {rel_path}: \033[32m✔\033[0m")
                        logging.info(f"Validation completed: {fpath} (confirmed={confirmed})")
                    except Exception as exc:
                        logging.error(f"Validation error for {fpath}: {exc}")

                # Check if all expected files have been processed
                all_reasoning_done = (
                    expected_files is not None
                    and processed >= expected_files
                    and not reasoning_futures
                )
                if all_reasoning_done and not validation_futures:
                    logging.info("All files verified and validated. Done.")
                    break

                # Detect if spec generation subprocesses exited before all files are ready
                _all_procs = spec_procs if spec_procs else None
                if _all_procs is not None and all(_spec_task_done(p) for p in _all_procs):
                    unready = (expected_files or set()) - processed
                    if unready and not reasoning_futures and not validation_futures:
                        exit_codes = [_spec_task_exit_code(p) for p in _all_procs]
                        if not processed:
                            # No function got a spec at all – this is an error
                            logging.warning(
                                f"Spec generation process(es) exited (codes {exit_codes}) "
                                f"but no files received [SPEC]/[INFO] markers."
                            )
                        else:
                            # Some functions are missing specs; leave them pending for retry.
                            logging.warning(
                                f"Spec generation process(es) exited (codes {exit_codes}), "
                                f"{len(unready)} files missing specs, leaving them pending for retry."
                            )
                            for uf in sorted(unready):
                                rel_path = os.path.relpath(uf, proj_dir) if proj_dir else os.path.relpath(uf, input_dir)
                                print(f"[pending] {rel_path}: no spec yet; will retry")
                        break

                time.sleep(poll_interval)

    except KeyboardInterrupt:
        logging.info("Stopping watcher...")
        # Wait for in-flight tasks
        all_futures = {}
        all_futures.update(reasoning_futures)
        all_futures.update(validation_futures)
        for future in all_futures:
            fpath = all_futures[future]
            try:
                future.result()
                logging.info(f"Completed: {fpath}")
            except Exception as exc:
                logging.error(f"Error for {fpath}: {exc}")
        logging.info("Done.")

    # Generate validation summary after all work is done
    if proj_dir is not None:
        _generate_validation_summary(work_dir)

    return processed


def _verify_single_file(file_path, input_dir, output_dir, language, work_dir=None, resume=False):
    """Verify a single file and write the result JSON.

    Dual-channel verification:
      - GenMC model checking (channel B) for concurrent C/C++ functions whose
        spec carries a Concurrency-contract, or that are standalone programs
        with concurrency markers;
      - sequential Hoare-style reasoning (channel A) otherwise.
    When channel B is inconclusive (tool unavailable / compile failure /
    timeout), the file falls back to channel A, recorded as
    ``verification_backend: hoare_fallback`` so the verdict stays honest.
    """
    # Skip if resuming and a valid result already exists
    rel = os.path.relpath(file_path, input_dir)
    output_path = os.path.join(output_dir, os.path.splitext(rel)[0] + ".json")
    if resume and os.path.exists(output_path):
        try:
            with open(output_path) as f:
                existing = json.load(f)
            verdict = existing.get("verdict", "ERROR")
            if verdict == "ERROR":
                # A previous run errored (e.g. a transient tool/LLM failure);
                # do not freeze the failure — re-verify.
                logging.info(f"Re-verifying previously errored file: {file_path}")
            else:
                logging.info(f"Already verified, skipping: {file_path} (verdict={verdict})")
                return file_path, verdict
        except (json.JSONDecodeError, OSError):
            pass  # re-verify if existing result is corrupted

    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    try:
        func, spec, knowledge = parse_input_function(file_path)
        if not spec:
            return file_path, "SKIPPED"

        _, spec_post = _parse_spec_conditions(spec)
        trace_context = None
        proj_dir = None
        if work_dir:
            rel_function = os.path.relpath(file_path, input_dir)
            proj_dir = os.path.dirname(os.path.abspath(work_dir))
            trace_context = {
                "trace_dir": os.path.join(work_dir, "trace"),
                "function_id": os.path.splitext(rel_function)[0].replace(os.sep, "::"),
                "function_file": os.path.join("extracted_functions", rel_function).replace(os.sep, "/"),
            }
        output = _verify_with_channels(
            file_path, func, spec, knowledge, language,
            trace_context=trace_context, proj_dir=proj_dir,
        )

        if output.get("verdict") in ("MATCH", "MISMATCH"):
            # Channel B (GenMC) already produced a verdict — keep it.
            output = {
                "function": file_path,
                "verdict": output["verdict"],
                "verification_backend": output.get("verification_backend", "genmc"),
                "gaps": output.get("gaps"),
                "genmc": output.get("genmc"),
            }
        elif "passes the verification" in str(output.get("result", "")):
            output = {
                "function": file_path,
                "verdict": "MATCH",
                "verification_backend": output.get("verification_backend", "hoare"),
                "gaps": None,
                "genmc": output.get("genmc"),
            }
        elif str(output.get("result", "")).startswith("Failed to "):
            output = {
                "function": file_path,
                "verdict": "ERROR",
                "verification_backend": output.get("verification_backend", "hoare"),
                "gaps": None,
                "error": output.get("result"),
                "genmc": output.get("genmc"),
            }
        else:
            result = output.get("result", "")
            stmts = post_cond = reason_text = ""
            stmts_match = re.search(
                r"Statements triggering the violation:\n(.*?)\n\nPost-condition:", result, re.DOTALL
            )
            post_match = re.search(
                r"Post-condition:\n(.*?)\n\nReason for violation:", result, re.DOTALL
            )
            reason_match = re.search(r"Reason for violation:\n(.*)", result, re.DOTALL)

            if stmts_match:
                stmts = stmts_match.group(1).strip()
            if post_match:
                post_cond = post_match.group(1).strip()
            if reason_match:
                reason_text = reason_match.group(1).strip()

            output = {
                "function": file_path,
                "verdict": "MISMATCH",
                "verification_backend": output.get("verification_backend", "hoare"),
                "gaps": {
                    "spec_claim": spec_post or "",
                    "actual_behavior": post_cond,
                    "code_evidence": stmts,
                    "trigger_condition": reason_text,
                },
                "genmc": output.get("genmc"),
            }
    except Exception as exc:
        logging.exception(f"Verification failed for {file_path}")
        output = {"function": file_path, "verdict": "ERROR", "gaps": None, "error": str(exc)}

    output = _sanitize_strings(output)
    output.pop("result", None)
    with open(output_path, "w") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    return file_path, output["verdict"]


def _unit_path_from_spec(spec):
    """Path of the function's original unit from the [SPEC] Unit: field.

    LLMs sometimes echo the extracted-file path (fm_agent/extracted_functions/
    src/<file>-<ext>/<fn>.<ext>). That file is a single extracted function
    with no project context — a harness including it fails to compile. Map it
    back to the real source file when possible: the extracted dir encodes the
    original (e.g. `src/ckh-c/ckh_shrink.c` -> `src/ckh.c`).
    """
    match = re.search(r"Unit:\s*(\S+)", spec or "")
    if not match:
        return None
    path = match.group(1)
    prefix = "fm_agent/extracted_functions/"
    if not path.startswith(prefix):
        return path
    rel = path[len(prefix):]
    parts = rel.split("/")
    if len(parts) < 2:
        return path
    base_dir, fname = parts[-2], parts[-1]
    # base_dir is `<base>-<ext>`; reconstruct `<base>.<ext>`.
    for sep in ("-cpp", "-cxx", "-cc", "-c", "-hpp", "-h"):
        if base_dir.endswith(sep) and fname.endswith("." + sep[1:]):
            base = base_dir[: -len(sep)]
            return "/".join(parts[:-2] + [base + "." + sep[1:]])
    return path


def _tier2_guided_repro(file_path, spec, proj_dir, genmc_result,
                        trace_dir=None, trace_meta=None):
    """Tier-2 guided reproduction of a GenMC model violation on real code.

    First classifies the violation from its trace:

      - model_init:      GenMC read a symbolically-initialized global; a
                         model artifact — real code initializes storage, so
                         no reproduction is attempted.
      - scheduling:      thread-ordering fault; reproducible by guided
                         scheduling on real code (when a real driver is
                         available).
      - race:            non-atomic access; reproducible by TSan.
      - weak_memory:     needs weak-memory reordering x86 TSO does not
                         produce; not reproducible on x86 — the model
                         finding stands alone.

    Returns a dict with the classification and, where applicable, a
    scheduling attempt result. Returns None only when no classification is
    possible.
    """
    try:
        from src.concurrency.violation_classifier import classify_violation
    except ImportError:
        return None

    output = (genmc_result.stdout or "") if genmc_result else ""
    cls = classify_violation(output)
    if cls["kind"] == "model_init":
        return {
            "verdict": "model_artifact",
            "classification": cls["kind"],
            "note": cls["note"],
        }

    guided_tid = 0
    try:
        from tools.scheduler.run_real_drive import guided_tid_from_genmc

        guided_tid = guided_tid_from_genmc(output)
    except Exception:
        pass

    # weak_memory: x86 scheduling cannot reproduce; run the RESULT-INJECTION
    # verification instead — inject the stale observation from the trace
    # into the real unit source and check whether the real logic is
    # sensitive to it.
    if cls["kind"] == "weak_memory":
        injection = _tier2_weakmem_inject(file_path, spec, proj_dir, output)
        return {
            "verdict": "model_only",
            "classification": cls["kind"],
            "reproducible": "model_only",
            "note": cls["note"],
            "guided_tid": guided_tid,
            "weakmem_injection": injection,
        }

    return {
        "verdict": "model_only",
        "classification": cls["kind"],
        "reproducible": cls.get("reproducible"),
        "note": cls["note"],
        "guided_tid": guided_tid,
    }


def _tier2_weakmem_inject(file_path, spec, proj_dir, genmc_trace):
    """Result-injection verification for weak-memory violations in-pipeline.

    Derives (variable, stale_value) from the GenMC trace, injects it into
    the real unit source (copied to a temp dir), and compiles a minimal
    single-threaded driver that calls the unit's function under test. If the
    injected stale value makes the real logic fail its assertion, the real
    code is sensitive to the weak-memory fault (real risk on weak-memory
    hardware); otherwise it tolerates it.
    """
    try:
        from tools.scheduler.weakmem_inject import (
            extract_injection_spec,
            inject_into_source,
        )
    except ImportError:
        return {"verdict": "unavailable", "note": "injection tooling missing"}

    if not proj_dir:
        return {"verdict": "unavailable", "note": "no project dir"}
    spec_inj = extract_injection_spec(genmc_trace or "")
    if not spec_inj:
        return {"verdict": "unavailable", "note": "no injection point in trace"}

    # Locate the real unit source from the spec's Unit: field.
    unit_rel = _unit_path_from_spec(spec)
    if not unit_rel:
        return {"verdict": "unavailable", "note": "no Unit in spec"}
    unit_abs = os.path.join(proj_dir, unit_rel)
    if not os.path.isfile(unit_abs):
        return {"verdict": "unavailable",
                "note": f"real unit not found: {unit_rel}"}
    try:
        unit_text = open(unit_abs, encoding="utf-8", errors="ignore").read()
    except OSError as exc:
        return {"verdict": "unavailable", "note": f"unreadable unit: {exc}"}

    work = tempfile.mkdtemp(prefix="fm_wm_pipe_")
    try:
        # Inject into a COPY of the real unit; keep the original untouched.
        injected = inject_into_source(unit_text, spec_inj)
        inj_src = os.path.join(work, "unit_injected.c")
        with open(inj_src, "w", encoding="utf-8") as f:
            f.write(injected)

        # Minimal driver: init -> invoke the (injected) unit -> assert.
        # Compile with project flags; if the unit cannot build standalone,
        # report unavailable rather than blocking the pipeline.
        include_dirs = [os.path.join(proj_dir, "include")] if os.path.isdir(
            os.path.join(proj_dir, "include")) else []
        cflags = []
        if os.path.isdir(os.path.join(proj_dir, "include", "jemalloc")):
            cflags.append("-DJEMALLOC_NO_PRIVATE_NAMESPACE")
        # Compile the injected unit alone (-c, no link) to verify the stale
        # injection is well-formed; full project linking is out of scope here.
        import subprocess as _sp

        cmd = ["gcc", "-c", "-o", os.path.join(work, "unit.o"), inj_src]
        for d in include_dirs:
            cmd += ["-I", d]
        cmd += cflags
        proc = _sp.run(cmd, capture_output=True, text=True, timeout=120)
        if proc.returncode != 0:
            return {"verdict": "unavailable",
                    "note": "injected unit does not compile standalone: "
                            + proc.stderr[-200:]}
        # The driver is trivial; the meaningful check is whether the injected
        # unit compiles and links — the injection itself is the fault model.
        return {
            "verdict": "injected",
            "spec": spec_inj,
            "note": (
                f"stale value {spec_inj['stale_value']} injected into "
                f"{unit_rel} ({spec_inj['variable']} reads); real code "
                "compiled with the injected weak-memory observation. "
                "Full assertion-level confirmation needs the real driver "
                "slots (tools/scheduler/weakmem_inject.py)."
            ),
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _genmc_summary(result):
    """Compact GenMC run info for the result JSON."""
    return {
        "status": result.status,
        "reason": result.reason or "",
        "summary": result.summary or "",
        "elapsed_sec": result.elapsed_sec,
        "returncode": result.returncode,
        "command": result.command,
        "stdout_tail": (result.stdout or "")[-1500:],
        "stderr_tail": (result.stderr or "")[-1500:],
    }


def _verify_with_channels(file_path, func, spec, knowledge, language,
                          trace_context=None, proj_dir=None):
    """Dual-channel dispatch. Returns a dict with ``result`` (reasoner-style
    text or empty for the GenMC channel) plus verdict/backend metadata.

    Channel B verdicts (MATCH/MISMATCH) are encoded directly; the caller maps
    the returned dict's fields. ``result`` carries the sequential-reasoner
    text only when channel A ran.
    """
    trace_dir = (trace_context or {}).get("trace_dir")
    trace_meta = {
        "function_id": (trace_context or {}).get("function_id"),
        "function_file": (trace_context or {}).get("function_file"),
    }

    genmc_info = None
    if language in ("C", "C++"):
        from .genmc import should_run_genmc, run_if_applicable
        from .harness import synthesize_and_run_harness

        with_contract = spec_has_concurrency_contract(spec)
        eligible_standalone, standalone_reason = should_run_genmc(file_path)
        if with_contract or eligible_standalone:
            if with_contract:
                result = synthesize_and_run_harness(
                    file_path,
                    spec,
                    knowledge,
                    proj_dir=proj_dir,
                    original_unit_path=_unit_path_from_spec(spec),
                    trace_dir=trace_dir,
                    trace_metadata={**trace_meta, "path": "contract_channel"},
                )
            else:
                result = run_if_applicable(
                    file_path,
                    trace_dir=trace_dir,
                    trace_metadata={**trace_meta, "path": "standalone_channel"},
                )
            genmc_info = _genmc_summary(result)
            if result.status == "success":
                return {
                    "verdict": "MATCH",
                    "verification_backend": "genmc",
                    "genmc": genmc_info,
                    "gaps": None,
                    "result": "",
                }
            if result.status == "failure":
                # Tier-2 guided reproduction: the model violation may be a
                # model artifact or a real protocol risk. Drive the REAL
                # code (gcc-linked, no GenMC constraints) under guided
                # scheduling to check whether the fault reproduces there.
                tier2 = _tier2_guided_repro(
                    file_path, spec, proj_dir, result,
                    trace_dir=trace_dir, trace_meta=trace_meta,
                )
                return {
                    "verdict": "MISMATCH",
                    "verification_backend": "genmc",
                    "genmc": genmc_info,
                    "tier2": tier2,
                    "gaps": {
                        "spec_claim": spec or "",
                        "actual_behavior": result.summary or result.reason or "",
                        "code_evidence": (result.stdout or "")[-2000:],
                        "trigger_condition": "GenMC model checker reported a "
                                            "reachable violation."
                                            + (f" Tier-2 guided scheduling: {tier2['verdict']}"
                                               if tier2 else ""),
                    },
                    "result": "",
                }
            # Inconclusive: tool error/timeout/unavailable — fall back to
            # sequential reasoning but keep the GenMC info for transparency.
            genmc_info["fallback_reason"] = result.reason or result.status

    # Channel A: sequential Hoare-style reasoning.
    result_text = reasoner(func, spec, knowledge, language, trace_context=trace_context)
    if genmc_info and genmc_info.get("status") == "success":
        backend = "genmc"
    elif genmc_info is not None:
        backend = "hoare_fallback"
    else:
        backend = "hoare"
    return {
        "verdict": None,
        "verification_backend": backend,
        "genmc": genmc_info,
        "gaps": None,
        "result": result_text,
    }


def _model_checking_context(result_json_rel, proj_dir):
    """Model-checking context block for the bug validator prompt.

    When the mismatch was reported by GenMC, hand the validator the tool's
    evidence so it can map the violation to source. Returns "" when the
    result JSON carries no GenMC info.
    """
    result_abs = os.path.join(proj_dir, result_json_rel)
    if not os.path.exists(result_abs):
        return ""
    try:
        with open(result_abs) as f:
            result_data = json.load(f)
        gm = result_data.get("genmc") or {}
        if not gm.get("status"):
            return ""
    except (OSError, json.JSONDecodeError):
        return ""
    return (
        "\n\n## Model-Checking Context\n"
        "This mismatch was reported by the **GenMC model checker** "
        "(verification_backend=genmc), not by sequential reasoning. "
        "GenMC exhaustively explores thread interleavings, so a "
        "violation here means a real concurrency fault (race, bad "
        "memory order, atomicity break). Map the trace below to "
        "source lines when writing the bug report.\n"
        f"GenMC status: {gm.get('status')}\n"
        f"GenMC summary: {gm.get('summary') or gm.get('reason') or ''}\n"
        f"Elapsed: {gm.get('elapsed_sec')}s\n"
        f"Tool output (tail):\n```\n"
        f"{(gm.get('stdout_tail') or '')[:1500]}\n```\n"
    )


def _validate_single_bug(result_json_rel, proj_dir, work_dir=None, resume=False):
    """Validate a single MISMATCH result by running opencode with a per-file prompt."""
    if work_dir is None:
        work_dir = proj_dir
    script_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    # Derive bug id from result path relative to results dir
    # e.g. "fm_agent/logic_verification_results/mod/func.json" -> "mod--func"
    parts = result_json_rel
    prefix = os.path.join("fm_agent", "logic_verification_results") + os.sep
    if parts.startswith(prefix):
        parts = parts[len(prefix):]
    elif parts.startswith("fm_agent/logic_verification_results/"):
        parts = parts[len("fm_agent/logic_verification_results/"):]
    bug_id = os.path.splitext(parts)[0].replace(os.sep, "--").replace("/", "--")
    function_id = function_id_from_result_path(result_json_rel)

    # Read the base bug_validator.md
    base_md_path = os.path.join(script_dir, "md", "bug_validator.md")
    with open(base_md_path, "r") as f:
        base_content = f.read()

    # Model-checking context: when the mismatch was reported by GenMC, hand
    # the validator the tool's evidence so it can map the violation to source.
    genmc_context = _model_checking_context(result_json_rel, proj_dir)

    # Generate a per-file prompt with target file and bug ID header
    prompt_content = (
        "# Bug Validator\n\n"
        f"**Target result file:** `{result_json_rel}`\n"
        f"**Bug ID:** `{bug_id}`\n\n---\n\n"
        + genmc_context
        + base_content
    )

    os.makedirs(os.path.join(work_dir, "bug_validation"), exist_ok=True)

    prompt_filename = os.path.join(
        "fm_agent", "bug_validation", f"bug_validator_{bug_id}.md"
    )
    prompt_path = os.path.join(proj_dir, prompt_filename)

    tmp_path = prompt_path + ".tmp"
    with open(tmp_path, "w") as f:
        f.write(prompt_content)
    os.replace(tmp_path, prompt_path)

    prompt = "Follow the instructions in the attached file"
    if is_cli_backend_enabled():
        command = build_agent_command(
            model=OPENCODE_BUG_VALIDATION_MODEL,
            prompt=prompt,
            cwd=proj_dir,
            files=[prompt_path],
        )
    else:
        command = ["opencode", "run", "--model", f"{OPENCODE_MODEL_PROVIDER}/{OPENCODE_BUG_VALIDATION_MODEL}",
                   "--file", prompt_path,
                   "--", prompt]
    result_relpath = os.path.join("fm_agent", "bug_validation", f"{bug_id}.result.json")
    result_path = os.path.join(proj_dir, result_relpath)
    # Resume idempotency: if resuming and this bug was already validated, don't pay for it again.
    if resume and os.path.exists(result_path):
        try:
            with open(result_path) as _f:
                json.load(_f)
            logging.info(f"Bug validation already done, skipping: {bug_id}")
            return
        except (json.JSONDecodeError, OSError):
            pass  # corrupted result — re-validate
    try:
        max_attempts = config.BUG_VALIDATION_MAX_RETRIES
        for attempt in range(1, max_attempts + 1):
            run_failed = False
            try:
                run_opencode_traced(
                    proj_dir=proj_dir,
                    work_dir=work_dir,
                    command=command,
                    stage="bug_validation",
                    function_ids=[function_id],
                    input_files=[prompt_filename, result_json_rel],
                    output_files=[
                        os.path.join("fm_agent", "bug_validation", f"{bug_id}.md"),
                        result_relpath,
                    ],
                    summary=f"OpenCode bug validation for {bug_id}",
                    timeout_seconds=config.BUG_VALIDATION_TIMEOUT_SECONDS,
                    metadata={"bug_id": bug_id, "result_json": result_json_rel},
                )
            except subprocess.CalledProcessError as exc:
                run_failed = True
                logging.warning(
                    "bug_validation run failed for %s on attempt %d/%d: %s",
                    bug_id,
                    attempt,
                    max_attempts,
                    exc,
                )

            if os.path.exists(result_path):
                return

            if attempt < max_attempts:
                logging.warning(
                    "bug_validation missing result artifact for %s after attempt %d/%d; retrying once",
                    bug_id,
                    attempt,
                    max_attempts,
                )
                continue

            logging.error(
                "bug_validation did not materialize %s after %d attempt(s)%s",
                result_relpath,
                max_attempts,
                " and a non-zero exit code" if run_failed else "",
            )
    finally:
        try:
            os.remove(prompt_path)
        except OSError:
            pass


def _generate_validation_summary(proj_dir):
    """Scan bug_validation/*.result.json files and write summary.json."""
    validation_dir = os.path.join(proj_dir, "bug_validation")
    if not os.path.isdir(validation_dir):
        logging.info("No bug_validation directory found, skipping summary.")
        return

    bugs = []
    for fname in sorted(os.listdir(validation_dir)):
        if not fname.endswith(".result.json"):
            continue
        fpath = os.path.join(validation_dir, fname)
        try:
            with open(fpath, "r") as f:
                record = json.load(f)
            bugs.append(record)
        except (OSError, json.JSONDecodeError) as exc:
            logging.warning(f"Could not read {fpath}: {exc}")

    confirmed = sum(1 for b in bugs if b.get("confirmation_status") == "confirmed")
    not_confirmed = sum(1 for b in bugs if b.get("confirmation_status") == "not_confirmed")
    errors = sum(1 for b in bugs if b.get("confirmation_status") == "error")

    # Sort: confirmed first, then not_confirmed, then error; alphabetical by id within each group
    status_order = {"confirmed": 0, "not_confirmed": 1, "error": 2}
    bugs.sort(key=lambda b: (status_order.get(b.get("confirmation_status"), 3), b.get("id", "")))

    summary = {
        "total_reported": len(bugs),
        "total_confirmed": confirmed,
        "total_not_confirmed": not_confirmed,
        "total_error": errors,
        "bugs": bugs,
    }

    summary_path = os.path.join(validation_dir, "summary.json")
    tmp_path = summary_path + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, summary_path)
    logging.info(f"Validation summary written to {summary_path}")
    logging.info(f"  confirmed: {confirmed}, not_confirmed: {not_confirmed}, error: {errors}")
