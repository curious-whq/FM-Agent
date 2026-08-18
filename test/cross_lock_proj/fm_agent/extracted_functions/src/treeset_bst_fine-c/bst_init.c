// [SPEC]
// Unit: src/treeset_bst_fine-c/bst_init.c
//
// bst_init(bst_t *t) -> void
//
// Pre-condition:
//   - t is a non-null pointer to an uninitialized bst_t.
//   - No other thread is concurrently accessing *t.
//
// Post-condition:
//   - t->head.key == INT_MIN (the sentinel key).
//   - t->head.child[0] == NULL and t->head.child[1] == NULL (empty tree).
//   - t->head.lock is initialized to the FREE state (lock.state == 0).
//   - The tree contains no user-inserted nodes.
// [SPEC]

// [INFO]
// tspin_init(tspin_t *lock) -> void
//   Pre-condition: lock points to an uninitialized tspin_t.
//   Post-condition: lock->state == 0 (FREE). The lock is ready for
//     tspin_acquire / tspin_release operations.
// [INFO]

void bst_init(bst_t *t)
{
    assert(t);
    t->head.key      = INT_MIN;
    t->head.child[0] = NULL;
    t->head.child[1] = NULL;
    tspin_init(&t->head.lock);
}
