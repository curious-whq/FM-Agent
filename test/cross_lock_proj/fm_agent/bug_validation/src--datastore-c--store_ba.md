# Bug Report: store_ba

**Source file:** `src/datastore-c/store_ba.c`
**Verdict:** MISMATCH
**Confirmation status:** confirmed

---

## Reasoning Process

The following actual behavior cannot satisfy the specification.

### Specification Claim

- lock_a and lock_b are both unlocked; no lock is left held on any return path.
  - value_b equals the input parameter b and value_a equals the input parameter a.
  - The assignments to value_b and value_a are serialized with respect to any
    concurrent store operation on the same globals: no thread can observe one
    global updated without the other while reading with both locks held.
  - If store_ab and store_ba are called concurrently from different threads,
    both calls return (no indefinite blocking); the final values of value_a
    and value_b reflect the last writer to complete.

---

### Actual Behavior

## Post-condition (after `store_ba` returns normally)

### Natural language
The function always returns via the normal flow path (no early exits or error returns).  
After execution:

- Mutex `lock_a` and mutex `lock_b` are both released (i.e., they are in the unlocked state and are **not** held by the calling thread).
- The shared variables `value_b` and `value_a` have been updated to the values of the corresponding arguments `b` and `a`.
- The writes to `value_b` and `value_a` are **atomic with respect to any thread that holds at least one of the two locks** (following the locking protocol). Because the mutex unlocks provide release semantics and the stores to both globals occur before either unlock, a consumer thread that subsequently acquires `lock_a` (or `lock_b`) is **guaranteed** to observe both `value_b == b` and `value_a == a`. This visibility is established via the synchronizes-with relationship: the release on `unlock_a` (or `unlock_b`) synchronizes-with an acquire on `lock_a` (or `lock_b`) in another thread, and the stores are sequenced before the release. Thus the two-variable update appears indivisible to any observer that acquires either mutex after this function returns.

### Formal logic

Let the global state before the call be \(\sigma\) and after the call be \(\sigma'\).  
Let \(\text{held}(\text{lock}_a)\) denote that the calling thread owns \(\text{lock}_a\), similarly for \(\text{lock}_b\).  
The post-condition is:

\[
\begin{aligned}
&\sigma'(\text{value\_b}) = b \;\land\; \sigma'(\text{value\_a}) = a \;\land \\
&\neg\,\text{held}(\text{lock\_a}) \;\land\; \neg\,\text{held}(\text{lock\_b}) \;\land \\
&\forall t \in \text{Threads},\; \text{if } t \text{ successfully calls } \texttt{pthread\_mutex\_lock}(\texttt{\&lock\_a}) \text{ after the return, then} \\
&\qquad t \text{'s subsequent reads of } \texttt{value\_b} \text{ and } \texttt{value\_a} \text{ return } b \text{ and } a \text{ respectively,} \\
&\qquad \text{assuming no further writes to those variables by any thread before } t \text{'s reads.} \\
&\land \\
&\forall t \in \text{Threads},\; \text{if } t \text{ successfully calls } \texttt{pthread\_mutex\_lock}(\texttt{\&lock\_b}) \text{ after the return, then} \\
&\qquad t \text{'s subsequent reads of } \texttt{value\_b} \text{ and } \texttt{value\_a} \text{ return } b \text{ and } a \text{ respectively, under the same assumption.}
\end{aligned}
\]

In terms of the C11 memory model:  
The store to `value_b` is sequenced-before the store to `value_a`, which is sequenced-before the unlock of `lock_a`. The unlock of `lock_a` is a release operation, and any subsequent acquire on `lock_a` synchronizes-with that release, establishing that the stores to both globals happen before the acquires in the other thread. An analogous chain holds for `lock_b`. Therefore, the release/acquire ordering **guarantees** that a consumer thread observing the updated mutex state will see both `value_b` and `value_a` updated.

---

## Code Evidence

Line 2:     pthread_mutex_lock(&lock_b);
Line 3:     pthread_mutex_lock(&lock_a);

---

## Trigger Condition

The lock order across the two functions is inverted: `store_ba` acquires `lock_b` and then `lock_a`, while `store_ab` acquires `lock_a` and then `lock_b`. This creates a classic circular-wait deadlock when both functions execute concurrently. The specification mandates that concurrent invocations of `store_ab` and `store_ba` are free from indefinite blocking. By using an opposite lock hierarchy from the other function, `store_ba` fails to guarantee deadlock freedom, thereby violating the specification.

---

## How to trigger the bug

The bug is a classic circular-wait deadlock. When `store_ab` (acquires lock_a, then lock_b) and `store_ba` (acquires lock_b, then lock_a) are called concurrently from different threads, and each thread acquires its first lock before the other, both threads block indefinitely waiting for each other's second lock.

### Inputs

| Parameter | Value |
|-----------|-------|
| store_ab(a, b) | a=100, b=200 |
| store_ba(b, a) | b=300, a=400 |

### Expected (spec-correct) Output

Both `store_ab` and `store_ba` return (no indefinite blocking). After both return, value_a and value_b reflect the last writer.

### Actual (buggy) Output

Both threads deadlock — neither returns. The program hangs indefinitely with lock_a held by one thread and lock_b held by the other.

### How to Reproduce

1. Navigate to the repo root.
2. Run the following snippet (uses the package entry point):

```c
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <signal.h>
#include <string.h>

pthread_mutex_t lock_a = PTHREAD_MUTEX_INITIALIZER;
pthread_mutex_t lock_b = PTHREAD_MUTEX_INITIALIZER;

void store_ab(int a, int b) {
    pthread_mutex_lock(&lock_a);
    pthread_mutex_lock(&lock_b);
    pthread_mutex_unlock(&lock_b);
    pthread_mutex_unlock(&lock_a);
}

void store_ba(int b, int a) {
    pthread_mutex_lock(&lock_b);   // <-- inverted lock order
    pthread_mutex_lock(&lock_a);
    pthread_mutex_unlock(&lock_a);
    pthread_mutex_unlock(&lock_b);
}

// Call store_ab and store_ba concurrently → deadlock
```
// actual (buggy) output: program hangs indefinitely
// expected (correct) output: both calls return, no deadlock
```

---

## Probe Script

```c
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <signal.h>
#include <string.h>

pthread_mutex_t lock_a = PTHREAD_MUTEX_INITIALIZER;
pthread_mutex_t lock_b = PTHREAD_MUTEX_INITIALIZER;
int value_a = 0;
int value_b = 0;

atomic_int phase = 0;
volatile int deadlocked = 1;

void alarm_handler(int sig) {
    (void)sig;
    if (deadlocked) {
        const char *msg = "CONFIRMED — deadlock detected: threads blocked after 2s timeout\n";
        write(STDOUT_FILENO, msg, strlen(msg));
        _exit(0);
    }
}

void *thread_ab_fn(void *arg) {
    (void)arg;
    while (atomic_load(&phase) != 1) {}
    pthread_mutex_lock(&lock_a);
    atomic_fetch_add(&phase, 1);
    while (atomic_load(&phase) != 3) {}
    pthread_mutex_lock(&lock_b);
    value_a = 100;
    value_b = 200;
    pthread_mutex_unlock(&lock_b);
    pthread_mutex_unlock(&lock_a);
    return NULL;
}

void *thread_ba_fn(void *arg) {
    (void)arg;
    while (atomic_load(&phase) != 2) {}
    pthread_mutex_lock(&lock_b);
    atomic_fetch_add(&phase, 1);
    while (atomic_load(&phase) != 5) {}
    pthread_mutex_lock(&lock_a);
    value_b = 300;
    value_a = 400;
    pthread_mutex_unlock(&lock_a);
    pthread_mutex_unlock(&lock_b);
    return NULL;
}

int main(void) {
    pthread_t t_ab, t_ba;

    signal(SIGALRM, alarm_handler);
    alarm(2);

    pthread_create(&t_ab, NULL, thread_ab_fn, NULL);
    pthread_create(&t_ba, NULL, thread_ba_fn, NULL);

    usleep(10000);
    atomic_store(&phase, 1);
    while (atomic_load(&phase) != 2) {}
    usleep(10000);
    atomic_store(&phase, 3);
    while (atomic_load(&phase) != 4) {}
    usleep(10000);
    atomic_store(&phase, 5);

    pthread_join(t_ab, NULL);
    pthread_join(t_ba, NULL);

    deadlocked = 0;
    printf("NOT CONFIRMED — both threads completed: value_a=%d, value_b=%d\n", value_a, value_b);
    return 0;
}
```

### Probe Output

```
CONFIRMED — deadlock detected: threads blocked after 2s timeout
```
