// [SPEC]
// Unit: src/treeset_bst_fine.c
//
// bst_add(bst_t *t, int key) -> bool
//
// Pre-condition:
//   - t is a valid pointer to an initialized bst_t whose head sentinel has key == INT_MIN.
//   - key != INT_MIN (INT_MIN is reserved for the sentinel).
//   - The BST ordering invariant holds for all nodes reachable from t->head.child[1].
//
// Post-condition:
//   - When key is not present in the tree at the start of the call: a new leaf node with
//     that key is inserted at the correct BST position, and the function returns true.
//   - When key is already present in the tree at the start of the call: the tree is
//     unmodified and the function returns false.
//   - After return, the BST ordering invariant still holds: for every node n, all keys
//     in n->child[0] are < n->key and all keys in n->child[1] are >= n->key.
//   - The new node, if inserted, is a heap-allocated bst_node_t with both child pointers
//     NULL and its lock in the FREE state.
//   - No node is ever orphaned: the new node is linked into the tree via parent->child[d]
//     only while the parent lock is held.
//   - The caller does not acquire ownership of any lock on return; all locks acquired
//     during traversal are released before return.
//
// Concurrency-contract:
//   Thread-safety: internally synchronized via per-node TTAS spinlocks with hand-over-hand
//     lock coupling.
//   Memory-ordering: tspin_acquire uses memory_order_acquire on the lock state.
//     For correct publication of a newly inserted node, tspin_release must use
//     memory_order_release so that all stores performed while holding the lock
//     (node initialization, parent->child[d] = n) happen-before the next
//     tspin_acquire on the same lock. Correctness requires the release-store to
//     the lock state to synchronize-with the next acquire-load.
//   Atomicity: under concurrent access, a key inserted by one thread is eventually
//     visible to other threads traversing the tree. A thread that acquires a node's
//     lock after the insert sees the fully initialized new node. No thread sees a
//     partially constructed or unlinked node.
//   Shared-state: bst_node_t::key (written by bst_add/node_alloc, read by all
//     traversal functions), bst_node_t::child[0]/child[1] (written by bst_add and
//     bst_remove, read by all traversal functions), bst_node_t::lock.state (acquired
//     and released by all traversal functions).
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
// [SPLIT]
// node_alloc(int key) -> bst_node_t *
//   Pre-condition: key is a valid int (key != INT_MIN).
//   Post-condition: returns a pointer to a newly heap-allocated bst_node_t with
//     the given key, both child pointers set to NULL, and lock in the FREE state.
//     Returns NULL if allocation fails.
// [INFO]

bool bst_add(bst_t *t, int key)
{
    assert(t);
    assert(key != INT_MIN && "INT_MIN is reserved for the head sentinel");

    bst_node_t *parent = &t->head;
    tspin_acquire(&parent->lock);

    for (;;) {
        /* The sentinel always has key == INT_MIN; real keys are larger,
         * so the first traversal step always goes to child[1]. */
        int d = (key > parent->key) ? 1 : 0;
        bst_node_t *curr = parent->child[d];

        if (curr == NULL) {
            /* Insert new leaf here. */
            bst_node_t *n = node_alloc(key);
            parent->child[d] = n;       /* publish under parent's lock      */
            tspin_release(&parent->lock); /* BUG: relaxed — may not be visible */
            return true;
        }

        if (curr->key == key) {
            /* Key already present. */
            tspin_release(&parent->lock);
            return false;
        }

        /* Hand over: acquire child before releasing parent. */
        tspin_acquire(&curr->lock);
        tspin_release(&parent->lock);
        parent = curr;
    }
}
