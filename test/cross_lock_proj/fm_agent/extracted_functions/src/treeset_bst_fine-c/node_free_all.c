// [SPEC]
// Unit: src/treeset_bst_fine.c
//
// node_free_all(bst_node_t *n) -> void
//
// Pre-condition:
//   - n is either NULL or points to a valid bst_node_t that is the root of a subtree
//     within a BST. No thread is concurrently accessing any node in the subtree.
//
// Post-condition:
//   - If n is NULL, the call returns immediately with no effect.
//   - Otherwise, every heap-allocated bst_node_t in the subtree rooted at n is freed.
//     After return, all memory that was reachable from n at entry is deallocated.
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

static void node_free_all(bst_node_t *n)
{
    if (!n) return;
    node_free_all(n->child[0]);
    node_free_all(n->child[1]);
    free(n);
}
