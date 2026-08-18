#include "treeset_bst_fine.h"

#include <assert.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>

/* ── helpers ──────────────────────────────────────────────────────── */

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

/* Recursively free all nodes rooted at 'n'. */
static void node_free_all(bst_node_t *n)
{
    if (!n) return;
    node_free_all(n->child[0]);
    node_free_all(n->child[1]);
    free(n);
}

/* ── bst_init / bst_destroy ───────────────────────────────────────── */

void bst_init(bst_t *t)
{
    assert(t);
    t->head.key      = INT_MIN;
    t->head.child[0] = NULL;
    t->head.child[1] = NULL;
    tspin_init(&t->head.lock);
}

void bst_destroy(bst_t *t)
{
    assert(t);
    node_free_all(t->head.child[1]);
    t->head.child[1] = NULL;
}

/*
 * bst_add — insert 'key' into the set.
 *
 * Returns true if the key was newly inserted, false if it already
 * existed. Uses hand-over-hand (lock-coupling) locking: the parent
 * lock is held while the child pointer is written, then released.
 *
 * The child-pointer write (`parent->child[d] = new_node`) and the
 * subsequent tspin_release on the parent form the publication barrier.
 * Because tspin_release uses memory_order_relaxed (see tspin.h), the
 * next thread to acquire the parent lock may observe a stale child
 * pointer under weak memory models.
 */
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

/*
 * bst_contains — membership query.
 *
 * Traverses the tree with hand-over-hand locking. Returns true iff
 * 'key' is present in the set.
 *
 * Reads of node->child[d] happen under the current node's lock. If a
 * prior bst_add released that node's lock with a relaxed store, the
 * child pointer read here may observe the pre-insertion value (NULL
 * or an older child) because no HB edge was established between the
 * inserter's write and this acquire.
 */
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

/*
 * bst_remove — remove 'key' from the set.
 *
 * Handles three cases: leaf removal, node with one child, node with
 * two children (replaces with in-order successor). Holds both the
 * target node's lock and its parent's lock during unlinking.
 *
 * Returns true if the key was found and removed, false otherwise.
 */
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
