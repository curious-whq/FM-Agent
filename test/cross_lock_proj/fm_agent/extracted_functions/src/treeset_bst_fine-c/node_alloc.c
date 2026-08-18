// [SPEC]
// Unit: src/treeset_bst_fine.c
//
// node_alloc(int key) -> bst_node_t *
//
// Pre-condition:
//   - key is a valid int (key != INT_MIN, which is reserved for the sentinel).
//
// Post-condition:
//   - Returns a pointer to a newly heap-allocated bst_node_t with the given key,
//     both child pointers (child[0], child[1]) set to NULL, and its lock initialized
//     to the FREE state.
//   - Returns NULL if memory allocation fails.
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

static bst_node_t *node_alloc(int key)
{
    bst_node_t *n = malloc(sizeof(bst_node_t));
    assert(n);
    n->key      = key;
    n->child[0] = NULL;
    n->child[1] = NULL;
    tspin_init(&n->lock);
    return n;
}
