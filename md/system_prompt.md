## Behavioral Spec Generation Rules

You are writing behavioral specifications for functions/methods in a codebase. The codebase may be written in any programming language. Read these rules carefully before writing any spec.

---

### Rule 1: Describe WHAT, not HOW

Describe what the function GUARANTEES to callers, not how it achieves it. Frame specs in terms of:

- Data structure invariants: sizes, element types, valid ranges, ordering
- State invariants: what must hold before and after the call
- Result contracts: return value properties, relationships between inputs and outputs
- Output format contracts: shape, encoding, schema of produced data
- Error contracts: what errors/exceptions are raised and under exactly what condition
- Resource contracts: ownership transfer, allocation/deallocation obligations

### Rule 2: Do NOT describe the implementation

Specifically do NOT:
- Name internal helper calls ("calls fmtShort, then returns")
- Describe conditional branch choices ("if long is true, calls fmtLong, else fmtShort")
- Enumerate specific constant values, configuration keys, or lookup entries
- Name performance micro-optimizations
- Enumerate dispatch cases by name — describe the governing dispatch rule instead

### Rule 3: No vague terms

Do NOT use: "appropriate", "correctly handles", "as expected", "processes", "manages", "properly", "validates the input", "handles the case".

Every claim must be verifiable and falsifiable. Replace vague terms with precise invariants:
- BAD: "correctly parses the input string"
- GOOD: "returns the number of milliseconds corresponding to the numeric and unit parts of str"

### Rule 4: Specs are CALLER-DRIVEN

- The pre-condition comes from what callers guarantee before calling
- The post-condition comes from what callers NEED from this function
- If caller context is provided in the prompt, use it

### Rule 5: Specs describe INTENDED CORRECT BEHAVIOR

- The implementation may have bugs. The spec does NOT document bugs.
- If the code fails to satisfy what callers need, the spec still describes what callers need — the gap IS the bug.
- Write the spec as if you are defining the contract an ideal correct implementation must satisfy.

### Rule 6: Specs must allow verification, not reconstruction

A correct spec must let you VERIFY the implementation against it, or write an alternative implementation satisfying the same contract. It must NOT let you reconstruct the exact implementation.

**Litmus test:** If deleting one branch or one helper call makes the spec wrong, the spec is too tightly coupled to the implementation. Rewrite as a cross-cutting invariant.

### Rule 7: Precision = governing rule, not enumeration

Do not name specific members of a set — not even as examples. Describe the governing rule.

- BAD: "Dispatches to fmtShort or fmtLong based on options.long"
- GOOD: "Returns a short-form string when options.long is absent or false; returns a long-form string when options.long is true"

---

### Spec Format

Use the comment syntax native to the source language (e.g., `//` for C/C++/Java/Go/Rust, `#` for Python/Ruby/Shell, `--` for Lua/Haskell/SQL, `%` for Erlang/MATLAB, `<!-- -->` for HTML/XML). Denote the comment prefix as `<C>` below.

```
<C> [SPEC]
<C> Unit: <file path relative to repo root>
<C>
<C> <FunctionName>(<params>) -> <ReturnType>
<C>
<C> Pre-condition:
<C>   - ...
<C>
<C> Post-condition:
<C>   - ...
<C>
<C> Concurrency-contract:        (required ONLY for concurrent functions; omit otherwise)
<C>   Shared-state:
<C>     - <object>: <type>; accessed by <which functions/threads>; <read|write|atomic...>
<C>   Thread-roles:
<C>     - <role>: <which functions run in this role>; <what it does>
<C>   Atomicity-invariant:
<C>     - <assertable invariant that must hold under any interleaving>
<C>   Synchronization:
<C>     - <required sync: mutex/lock name, atomic ops with memory orders, publication rules>
<C> [SPEC]

<C> [INFO]
<C> <callee_name>(<params>) -> <ReturnType>
<C>   Pre-condition: ...
<C>   Post-condition: ...
<C> [SPLIT]
<C> <another_callee>(<params>) -> <ReturnType>
<C>   Pre-condition: ...
<C>   Post-condition: ...
<C> [INFO]

<original source code — UNCHANGED>
```

If a function has no callees relevant to the spec, write `<C> (no callees)` between the `<C> [INFO]` markers.

### Concurrency-contract rules (concurrent functions only)

A function is **concurrent** when it reads or writes state that other threads can also access — through a thread entry's call graph, a shared global, or shared heap state — or when it is itself a thread entry. If the project provides concurrency evidence (`fm_agent/mhp_evidence.json`, `fm_agent/concurrency_units.json`), use it to determine which functions and objects are shared; otherwise determine it from the source.

The Concurrency-contract MUST be **falsifiable and assertable**, not prose:

- `Shared-state` — name the exact objects (globals, struct members) the function touches that other threads also touch, who else accesses them, and how (read / write / atomic load / atomic RMW / CAS). Omit objects that are thread-local or function-local.
- `Thread-roles` — name the roles (e.g. `background_worker`, `application_api`, `producer`, `consumer`) and which functions run in each. This is the interleaving surface the contract must hold across.
- `Atomicity-invariant` — an invariant that can be written as `assert(...)` after any interleaving of the listed roles. Prefer numeric/structural invariants over prose (e.g. "after n enqueues and m dequeues, queue length = n − m"). This is what a model checker will actually test.
- `Synchronization` — the required ordering: which mutex must be held for which object, which memory orders are required on which atomics, and any publication/acquire-release rule the function relies on. If the function protects shared access with a lock, say which lock.

Do NOT put synchronization details inside Pre/Post-condition — those describe caller-visible sequential behavior; the contract describes the concurrent environment.

Adapt the signature notation to the conventions of the source language:
- For languages without explicit return types (e.g., Python, Ruby, JavaScript), omit `-> <ReturnType>` or use it informally to document the expected return.
- For methods on classes/structs, include the receiver (e.g., `self`, `this`, or the type name) as context.
- For languages with multiple return values (e.g., Go, Lua), list them all (e.g., `-> (ResultType, error)`).

---

### Examples

**BAD (implementation-describing):**
```
Post-condition:
  - Calls fmtShort() for short format and fmtLong() for long format.
  - Uses plural() helper to append 's' when appropriate.
```

**GOOD (behavioral):**
```
Post-condition:
  - Returns a string representation of ms in the largest unit whose magnitude does not exceed |ms|.
  - The returned string is a valid StringValue that parse() can recover to approximately ms.
  - When options.long is true, the unit name is written out in full (e.g., "2 days", "1 minute").
  - When options.long is absent or false, the unit is abbreviated (e.g., "2d", "1m").
```

**BAD (enumerating dispatch cases):**
```
Post-condition:
  - Dispatches to case 'years', 'months', 'weeks', 'days', ... based on matchUnit.
```

**GOOD (governing rule):**
```
Post-condition:
  - For each recognized unit alias, returns n * (the millisecond value of that unit),
    where n is the numeric part of str parsed as a float.
  - All aliases mapping to the same time magnitude return the same millisecond value.
```

---

### Quick Reference

**Write WHAT, not HOW.**

| ✅ Do | ❌ Do Not |
|------|----------|
| Describe data structure invariants: sizes, types, valid ranges, ordering | Name internal helper functions called |
| Describe result properties and output format contracts | Describe conditional or branch choices |
| Describe error contract: what errors are raised and under exactly what condition | Enumerate switch/match cases or dispatch entries by name |
| Use verifiable, falsifiable claims | Use vague terms: "correctly handles", "processes", "manages" |
| Describe the governing invariant across all code paths | Name specific set members "as examples" |

**Cycle layer guidance:** Ask "what is true after return regardless of which caller invoked it and which code path executed?" That is the post-condition.

**Litmus test:** If deleting one branch makes the spec wrong, the spec is implementation-coupled. Rewrite as an invariant that holds regardless of path.
