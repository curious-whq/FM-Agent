# Bug Report: uqueue_deq

**Source file:** `fm_agent/extracted_functions/src/unbounded_queue-c/uqueue_deq.c`
**Verdict:** MISMATCH
**Confirmation status:** confirmed

---

## Reasoning Process

The following actual behavior cannot satisfy the specification.

### Specification Claim

- If the queue is logically empty (head and tail point to the same node and that node's next pointer is NULL): returns NULL, makes no modification to q, and does not call reclaim
  - If the queue is not empty:
    - Returns the data pointer from the node that was the immediate successor of the head at the moment the head-advancing CAS succeeds
    - The returned data was previously supplied as the data argument to some uqueue_enq call
    - Advances q->head past the old head node to its successor, which becomes the new sentinel
    - If reclaim is non-NULL and the old head is not the embedded sentinel, calls reclaim(old_head, arg) exactly once; the sentinel is never passed to reclaim
  - The dequeued node is removed from q: no subsequent dequeue returns the same data pointer from the same node
  - Dequeue order is FIFO with respect to enqueue order: if enqueue A happens-before enqueue B in the same queue, then dequeue returns A's data before B's data, modulo concurrent racing where the relative order of overlapping enqueues is not defined
  - The load of first->next establishes a happens-before relationship with the enqueuer's seq_cst CAS that published that node, guaranteeing that the subsequent plain read of next->data observes the value written by the enqueuer

---

### Actual Behavior

**Post-condition (natural language)**

If the queue is observed to be empty (head equals tail and the heads next pointer is NULL, as seen from a consistent snapshot), the function returns NULL, makes no change to the queue, and does not reclaim any node.

Otherwise, the function dequeues the node immediately following the sentinel (the heads successor). It reads the payload (`data`) from that node via a plain memory access, which races with any concurrent enqueuers plain store; because the preceding load of the `next` pointer is performed with `memory_order_relaxed`, no happensbefore relationship is established between the enqueuers data store and the dequeuers data load. The dequeuer then atomically advances the head pointer (using a sequentiallyconsistent compareandswap) to skip the dequeued node. On success, the dequeued node becomes unreachable from the head. If a nonNULL `reclaim` callback is supplied and the dequeued node is not the queues sentinel, the callback is invoked with that node and the opaque `arg` pointer, after which the node may no longer be accessed by the caller. The function returns the value that was read from the dequeued nodes `data` field (which, due to the relaxed nextpointer load, may be stale, inconsistent, or otherwise not correspond to the value written by the enqueuer that linked the node). The head and tail fields are accessed with sequentiallyconsistent loads and CAS operations, providing happensbefore ordering among all threads that manipulate the queues head and tail pointers, but this ordering does not extend to the nodes data field.

If the head CAS fails, the function retries the entire operation, eventually either returning NULL (empty queue) or successfully dequeuing a node.

---

**Post-condition (formal logic)**

Let the queue `q` have fields:
- `head : _Atomic uintptr_t` — a stamped pointer to a `uqueue_node_t`.
- `tail : _Atomic uintptr_t` — a stamped pointer to a `uqueue_node_t`.

On entry, `q->head` and `q->tail` are sequentially-consistent loaded to obtain nodes `first` and `last`. The field `first->next` is loaded with `memory_order_relaxed` (via `sp_get_rlx`), which provides no inter-thread ordering guarantee. The subsequent plain read of `next->data` therefore has no happens-before relationship with the enqueuer's plain write of `node->data`. The specification requires that this load establishes a happens-before edge (e.g., via `memory_order_seq_cst`), but the implementation does not provide it, creating a data race.

---

## Code Evidence

Line 8: uqueue_node_t *next  = sp_get_rlx(&first->next, &n_stamp);

---

## Trigger Condition

The load of first->next uses relaxed memory ordering (sp_get_rlx), which does not establish a happens-before relationship with the enqueuer's seq_cst CAS that published the node. Consequently, the subsequent plain read of next->data (Line 18) may not observe the value written by the enqueuer. Under a weak memory model or C11 data-race semantics, the dequeuer may retrieve a stale or indeterminate data pointer. For example, starting with an empty queue (head=tail=sentinel, sentinel.next=NULL), thread A enqueues node nd with data=0x1234 and links it via a seq_cst CAS; thread B then calls uqueue_deq and, after the consistent snapshot, reads first->next (sentinel.next) using sp_get_rlx, obtaining the pointer to nd. Because no ordering is established, thread B's subsequent plain read of nd->data (Line 18) may see a value other than 0x1234 (e.g., NULL or some old stack content). This violates the specification requirement that "the returned data was previously supplied as the data argument to some uqueue_enq call" and that "the load of first->next establishes a happens-before relationship with the enqueuer's seq_cst CAS, guaranteeing that the subsequent plain read of next->data observes the value written by the enqueuer."

---

## How to trigger the bug

Two threads concurrently access the queue. Thread A enqueues a node with a known data value. Thread B dequeues, and with a specific interleaving under a weak memory model, the plain read of `node->data` in the dequeuer races with the plain write in the enqueuer because the relaxed load of `first->next` does not establish a happens-before relationship.

### Inputs

| Parameter | Value |
|-----------|-------|
| q | previously initialized uqueue_t |
| node | stamp-aligned uqueue_node_t |
| data | 0x1234 |
| reclaim | NULL |

### Expected (spec-correct) Output

`0x1234` — the data value written by the enqueuer, consistently observed by the dequeuer because the load of `first->next` (spec requires `memory_order_seq_cst`) synchronizes-with the enqueuer's seq_cst CAS.

### Actual (buggy) Output

Potentially any value (e.g., NULL, garbage, or 0x1234 depending on interleaving), because the relaxed load (`sp_get_rlx`) does not synchronize-with the enqueuer's CAS; the subsequent plain read of `next->data` is a data race.

### How to Reproduce

1. Navigate to the repo root.
2. Compile and run the GenMC harness using the FM-Agent GenMC wrapper:

```bash
python3 /home/whq/Desktop/code_list/FM-Agent/main.py genmc \
  fm_agent/bug_validation/_probe_src--unbounded_queue-c--uqueue_deq.c \
  --memory-model rc11 --json --arg=-print-error-trace
```

3. GenMC reports `Error: Non-atomic race!` between the enqueuer's plain write of `node->data` (unbounded_queue.c:37) and the dequeuer's plain read of `next->data` (unbounded_queue.c:126).

---

## Probe Script

```c
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include "../../src/unbounded_queue.h"
#include "../../src/unbounded_queue.c"

static uqueue_t q;
static uqueue_node_t node __attribute__((aligned(UQUEUE_ALIGN)));

void *thread_enqueuer(void *arg) {
    (void)arg;
    uqueue_enq(&q, &node, (void *)0x1234);
    return NULL;
}

void *thread_dequeuer(void *arg) {
    (void)arg;
    void *data = uqueue_deq(&q, NULL, NULL);
    if (data != NULL)
        assert(data == (void *)0x1234);
    return NULL;
}

int main(void) {
    uqueue_init(&q);

    pthread_t te, td;
    pthread_create(&td, NULL, thread_dequeuer, NULL);
    pthread_create(&te, NULL, thread_enqueuer, NULL);
    pthread_join(te, NULL);
    pthread_join(td, NULL);
    return 0;
}
```

### Probe Output

```
GenMC v0.17.0 (LLVM 18.1.8)
Copyright (C) 2024 MPI-SWS. All rights reserved.

*** Compilation complete.
*** Transformation complete.
*** Estimation complete.
Total executions estimate: 4 (+- 1)
Time to completion estimate: 0.01s
Error: Non-atomic race!
Event (1, 14) conflicts with event (2, 1) in graph:
<-1, 0> :
	(0, 1): Wrlx (q.sentinel.next, 0) unbounded_queue.c:13
	...
[thread_dequeuer] unbounded_queue.c: 126: void *data = next->data;
Trace to (2, 1):
[thread_enqueuer] unbounded_queue.c: 37: node->data = data;

*** Verification unsuccesful.
Number of complete executions explored: 1
Total wall-clock time: 0.03s
```
