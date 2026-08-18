#include <assert.h>
#include <limits.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>

typedef struct {
    _Atomic int state;
} tspin_t;

typedef struct bst_node_s {
    int key;
    struct bst_node_s *child[2];
    tspin_t lock;
} bst_node_t;

typedef struct {
    bst_node_t head;
} bst_t;

static inline void tspin_init(tspin_t *l) {
    atomic_store_explicit(&l->state, 0, memory_order_relaxed);
}
static inline void tspin_acquire(tspin_t *l) {
    for (;;) {
        while (atomic_load_explicit(&l->state, memory_order_relaxed) == 1)
            ;
        if (atomic_exchange_explicit(&l->state, 1, memory_order_acquire) == 0)
            return;
    }
}
static inline void tspin_release(tspin_t *l) {
    atomic_store_explicit(&l->state, 0, memory_order_relaxed);
}

static bst_node_t *node_alloc(int key)
{
    (void)key;
    return NULL;
}

void bst_init(bst_t *t)
{
    assert(t);
    t->head.key      = INT_MIN;
    t->head.child[0] = NULL;
    t->head.child[1] = NULL;
    tspin_init(&t->head.lock);
}

bool bst_add(bst_t *t, int key)
{
    assert(t);
    assert(key != INT_MIN);

    bst_node_t *parent = &t->head;
    tspin_acquire(&parent->lock);

    for (;;) {
        int d = (key > parent->key) ? 1 : 0;
        bst_node_t *curr = parent->child[d];

        if (curr == NULL) {
            bst_node_t *n = node_alloc(key);
            parent->child[d] = n;
            tspin_release(&parent->lock);
            return true;
        }

        if (curr->key == key) {
            tspin_release(&parent->lock);
            return false;
        }

        tspin_acquire(&curr->lock);
        tspin_release(&parent->lock);
        parent = curr;
    }
}

int main(void)
{
    bst_t t;
    bst_init(&t);

    bool empty_before = (t.head.child[1] == NULL);
    bool result = bst_add(&t, 5);
    bool node_added = (t.head.child[1] != NULL);

    if (result == true && !node_added) {
        printf("CONFIRMED — bst_add returned true but no node was inserted (allocation failure not handled)\n");
        printf("  result=%d, node_added=%d, empty_before=%d\n", result, node_added, empty_before);
    } else if (result == false && !node_added) {
        printf("NOT CONFIRMED — bst_add correctly returned false when allocation failed\n");
    } else {
        printf("NOT CONFIRMED — unexpected state: result=%d, node_added=%d\n", result, node_added);
    }

    return 0;
}
