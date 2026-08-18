// [SPEC]
// Unit: src/treeset_bst_fine-c/bst_remove.c
//
// bst_remove(bst_t *t, int key) -> bool
//
// Pre-condition:
//   - t is non-null and has been initialized via bst_init (head sentinel with key=INT_MIN exists)
//   - key != INT_MIN
//   - The tree satisfies the BST ordering invariant: for every node n, all keys in n->child[0] < n->key and all keys in n->child[1] >= n->key
//   - No locks on any tree node are held by the calling thread
//
// Post-condition:
//   - If key was present in the tree before the call: key is removed, the BST ordering invariant is preserved for all remaining nodes, the memory of the removed node is freed, and returns true
//   - If key was not present in the tree before the call: the tree is unmodified (same set of keys, same structure) and returns false
//   - All locks acquired during traversal are released before returning
//   - No dangling references remain in the tree: any node whose memory is freed has been unlinked from all parent/child pointers before the free
//   - The sentinel head node is never freed or removed
//
// Concurrency-contract:
//   Thread-safety: lock-guarded
//   Memory-ordering: the tspin_release call that follows the unlinking of a removed node from its parent must provide memory_order_release to publish the modification to the next acquirer of the parent lock. The implementation uses memory_order_relaxed, which does not establish a synchronizes-with edge with the next tspin_acquire and is insufficient for correctness.
//   Atomicity: a removal is serializable with respect to concurrent insertions, removals, and lookups — another thread either observes the key as fully present (with its subtree intact) or fully absent (unlinked), never a partially spliced tree
//   Shared-state: all bst_node_t nodes reachable from t->head, specifically each node's key (written by bst_add/bst_remove, read by all operations), child[0]/child[1] pointers (written by bst_add/bst_remove, read by all operations), and lock.state (written by acquirer/releaser, read by concurrent acquirers)
// [SPEC]

// [INFO]
// tspin_acquire(tspin_t *l) -> void
//   Pre-condition: l is non-null and the calling thread does not already hold l
//   Post-condition: l->state == HELD and the calling thread holds the lock; any stores by the previous holder that were visible via a release on l are now visible to this thread
// [SPLIT]
// tspin_release(tspin_t *l) -> void
//   Pre-condition: l is non-null and the calling thread holds l
//   Post-condition: l->state == FREE; all prior writes by this thread are published (depending on the memory ordering used for the store)
// [SPLIT]
// free(void *ptr) -> void
//   Pre-condition: ptr is non-null and was previously returned by malloc; ptr has been unlinked from all reachable data structures and no other thread holds a reference to it
//   Post-condition: the memory at ptr is deallocated; any access to *ptr after this call is undefined behavior
// [INFO]

bool bst_remove(bst_t *t, int key)
{
    assert(t);
    assert(key != INT_MIN);

    bst_node_t *parent = &t->head;
    bst_node_t *curr   = NULL;
    tspin_acquire(&parent->lock);

    for (;;) {
        int d = (key > parent->key) ? 1 : 0;
        curr  = parent->child[d];

        if (curr == NULL) {
            tspin_release(&parent->lock);
            return false;
        }

        tspin_acquire(&curr->lock);

        if (curr->key == key)
            break;

        tspin_release(&parent->lock);
        parent = curr;
    }

    /* parent and curr are both locked; curr->key == key */
    bst_node_t *left  = curr->child[0];
    bst_node_t *right = curr->child[1];
    int d = (key > parent->key) ? 1 : 0;

    if (left == NULL || right == NULL) {
        /* Zero or one child: splice out. */
        bst_node_t *child = (left != NULL) ? left : right;
        parent->child[d] = child;
        tspin_release(&curr->lock);
        tspin_release(&parent->lock);
        free(curr);
        return true;
    }

    /* Two children: find in-order successor (leftmost in right subtree).
     * We need to lock the successor and its parent while curr is still
     * locked to prevent concurrent modification. */
    tspin_acquire(&right->lock);

    if (right->child[0] == NULL) {
        /* right is the immediate successor */
        curr->key      = right->key;
        curr->child[1] = right->child[1];
        tspin_release(&right->lock);
        tspin_release(&curr->lock);
        tspin_release(&parent->lock);
        free(right);
        return true;
    }

    /* Walk down to leftmost with hand-over-hand */
    bst_node_t *succ_p = right;
    bst_node_t *succ   = right->child[0];
    tspin_acquire(&succ->lock);

    while (succ->child[0] != NULL) {
        bst_node_t *tmp = succ->child[0];
        tspin_acquire(&tmp->lock);
        tspin_release(&succ_p->lock);
        succ_p = succ;
        succ   = tmp;
    }

    curr->key         = succ->key;
    succ_p->child[0]  = succ->child[1];
    tspin_release(&succ->lock);
    tspin_release(&succ_p->lock);
    tspin_release(&curr->lock);
    tspin_release(&parent->lock);
    free(succ);
    return true;
}
