// [SPEC]
// Unit: src/treeset_bst_fine-c/bst_destroy.c
//
// bst_destroy(bst_t *t) -> void
//
// Pre-condition:
//   - t is non-null and was previously initialized by bst_init.
//   - No thread is concurrently accessing any node reachable from t.
//
// Post-condition:
//   - Every heap-allocated bst_node_t that was reachable from t->head.child[1]
//     at entry is freed.
//   - t->head.child[1] is set to NULL.
//   - The head sentinel embedded in t (which is not heap-allocated) is not freed
//     and its key remains INT_MIN.
// [SPEC]

// [INFO]
// node_free_all(bst_node_t *node) -> void
//   Pre-condition: node is either NULL or points to a valid bst_node_t.
//   Post-condition: All bst_node_t nodes in the subtree rooted at node are freed.
//     If node is NULL, the call returns immediately with no effect.
// [INFO]

void bst_destroy(bst_t *t)
{
    assert(t);
    node_free_all(t->head.child[1]);
    t->head.child[1] = NULL;
}
