// [SPEC]
// Unit: src/treeset_bst_fine.c
//
// bst_contains(bst_t *t, int key) -> bool
//
// Pre-condition:
//   - t is a valid pointer to an initialized bst_t whose head sentinel has key == INT_MIN.
//   - The BST ordering invariant holds for all nodes reachable from t->head.child[1].
//
// Post-condition:
//   - Returns true iff key equals the key of some node in the tree at the time that node
//     is examined during the traversal; returns false otherwise.
//   - The tree is not modified: no allocations, no deallocations, no pointer updates,
//     and no key changes occur.
//   - The BST ordering invariant is preserved.
//   - The caller does not acquire ownership of any lock on return; all locks acquired
//     during traversal are released before return.
//
// Concurrency-contract:
//   Thread-safety: internally synchronized via per-node TTAS spinlocks with hand-over-hand
//     lock coupling.
//   Memory-ordering: tspin_acquire uses memory_order_acquire on the lock state.
//     For a concurrent insertion to be visible to this search, the tspin_release in the
//     inserting thread must use memory_order_release so that the write to
//     parent->child[d] happens-before this search's tspin_acquire on the same lock.
//     Without release semantics on the store, a concurrent insertion may not be visible
//     even after the lock is acquired.
//   Atomicity: a concurrent bst_add that inserts key may or may not be reflected in
//     the result of this bst_contains, depending on timing. However, the search never
//     observes a partially constructed node, because the hand-over-hand protocol ensures
//     a node's lock is acquired only after its parent's lock was held, and a node is
//     published only while its parent lock is held.
//   Shared-state: bst_node_t::key (read by bst_contains, written by bst_add/node_alloc),
//     bst_node_t::child[0]/child[1] (read by bst_contains, written by bst_add and
//     bst_remove), bst_node_t::lock.state (acquired and released by all traversal
//     functions).
// [SPEC]

// [INFO]
// tspin_acquire(tspin_t *l) -> void
//   Pre-condition: l is a valid pointer to an initialized tspin_t.
//   Post-condition: the calling thread holds the lock. The lock state is atomically
//     set to HELD with memory_order_acquire semantics, establishing a
//     synchronizes-with edge with the prior release.
// [SPLIT]
// tspin_release(tspin_t *l) -> void
//   Pre-condition: the calling thread holds the lock pointed to by l.
//   Post-condition: the lock state is atomically set to FREE with
//     memory_order_release semantics, so that all prior writes by this thread
//     happen-before any subsequent acquire of the same lock by another thread.
// [INFO]

bool bst_contains(bst_t *t, int key)
{
    assert(t);

    bst_node_t *curr = &t->head;
    tspin_acquire(&curr->lock);

    for (;;) {
        int d = (key > curr->key) ? 1 : 0;
        bst_node_t *next = curr->child[d];

        if (next == NULL) {
            tspin_release(&curr->lock);
            return false;
        }

        if (next->key == key) {
            tspin_release(&curr->lock);
            return true;
        }

        tspin_acquire(&next->lock);
        tspin_release(&curr->lock);
        curr = next;
    }
}
