# Spec Generation — Process One Batch

You are given a single batch prompt file path in the prompt. Your ONLY job is to generate behavioral specs for the functions listed in that batch. Do NOT run any other scripts or orchestrate anything — just read, generate, and write.

---

## Instructions

1. Read the batch prompt `.txt` file specified in the prompt — it lists the functions to spec and provides caller expectations
2. Read `fm_agent/spec_prompts/system_prompt.md` for mandatory spec format rules
3. Read any domain context files mentioned in the batch prompt (e.g., `engine_overview.txt`, `phase_NN_types.txt`)
4. For EACH function listed in the batch prompt:
   a. Read the extracted function file
   b. If layer > 0, read earlier-layer caller specs mentioned in the batch prompt
   c. Generate a behavioral spec following the `[SPEC]` format
   d. Generate callee expectations in `[INFO]` format
   e. Write the COMPLETE file — prepend `[SPEC]` and `[INFO]` blocks, followed by the **UNCHANGED** original source code
   f. Save the file back to the **SAME path** (overwriting the original)

---

## Spec Format

Replace `<comment>` with the single-line comment prefix for the source language (`//` for C++/Java/Go/Rust/JavaScript/TypeScript, `#` for Python/Ruby/Shell, etc.):

```
<comment> [SPEC]
<comment> Unit: <file path relative to repo root>
<comment>
<comment> <FunctionName>(<params>) -> <ReturnType>
<comment>
<comment> Pre-condition:
<comment>   - ...
<comment>
<comment> Post-condition:
<comment>   - ...
<comment>
<comment> Concurrency-contract:          (include ONLY for concurrent functions — see rule below)
<comment>   Thread-safety: ...
<comment>   Memory-ordering: ...
<comment>   Atomicity: ...
<comment>   Shared-state: ...
<comment> [SPEC]

<comment> [INFO]
<comment> <callee_name>(<params>) -> <ReturnType>
<comment>   Pre-condition: ...
<comment>   Post-condition: ...
<comment> [SPLIT]
<comment> <another_callee>(<params>) -> <ReturnType>
<comment>   Pre-condition: ...
<comment>   Post-condition: ...
<comment> [INFO]

<original source code unchanged>
```

If the function has no callees: `<comment> (no callees)` between the `<comment> [INFO]` markers.

---

## Rules

| ✅ Do | ❌ Do Not |
|------|----------|
| Describe data invariants: lengths, types, encoding, valid ranges | Name internal helper functions called |
| Describe sort order and output format contracts | Describe loop structure or branch choices |
| Describe error contract: what throws and under what exact condition | Enumerate switch cases or dispatch entries by name |
| Use verifiable, falsifiable claims | Use vague terms: "correctly handles", "processes", "manages" |
| Describe the governing invariant across all code paths | Name specific set members "as examples" |

```
MUST NOT modify source code — only prepend [SPEC] and [INFO] blocks
MUST follow system_prompt.md rules: behavioral specs, not implementation descriptions
MUST process ALL functions in the batch — do not stop early
```

---

## CONCURRENCY SPEC RULE (C/C++ only)

**For any function whose body uses `pthread_*`, `atomic_*`, `memory_order_*`, `mutex`,
`std::thread`, `std::atomic`, `_Atomic`, or similar concurrency primitives:**

You MUST add a `Concurrency-contract:` block inside the `[SPEC]` section,
after `Post-condition:`. All four sub-fields are required (omit only if genuinely not applicable):

- **`Thread-safety:`** — one of: `none`, `lock-guarded`, `lock-free`, `wait-free`.
- **`Memory-ordering:`** — describe what ordering guarantee each atomic op provides across threads.
  If all ops use `memory_order_relaxed`, write `"no ordering guarantee between threads"`.
  Do NOT omit this field.
- **`Atomicity:`** — the invariant that callers rely on under concurrent execution.
- **`Shared-state:`** — which variables are shared, who reads, who writes.

Write the INTENDED correct concurrency contract (Rule 5 applies). If the implementation uses
`memory_order_relaxed` where release/acquire is required for correctness, the spec must say
what release/acquire is required — the gap IS the bug.

**Example — SPSC ring buffer with buggy relaxed ordering:**

```
// Concurrency-contract:
//   Thread-safety: lock-free (SPSC: single producer, single consumer only)
//   Memory-ordering: the store to buf[tail % size] must synchronize-with the consumer's
//     load of buf[head % size]; and the store to tail must synchronize-with the consumer's
//     load of tail. Correct implementation requires memory_order_release on the tail store
//     and memory_order_acquire on the tail load. Using memory_order_relaxed for all ops
//     (as in this implementation) provides no ordering guarantee and is insufficient.
//   Atomicity: a value stored by enqueue is either fully visible to dequeue or not visible
//     at all — partial visibility (consumer sees updated tail but stale buf entry) is a violation.
//   Shared-state: buf (producer writes, consumer reads), tail (producer writes, consumer reads),
//     head (consumer writes, producer reads)
```

**You MUST complete ALL functions in the batch before exiting.**

---

## IMPORTANT: Tool Usage

- Use the **Read** tool to read files. Do NOT output raw JSON tool calls like `[tool_use: read, input: {...}]` — that is plain text and will NOT execute.
- Use the **Write** tool to save files. Do NOT output raw JSON tool calls like `[tool_use: write, input: {...}]`.
- If a file read or write does not produce a tool response, you used the wrong format. Stop and retry with the correct tool.
