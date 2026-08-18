#include "unbounded_queue.h"

#include <assert.h>
#include <stddef.h>

void uqueue_init(uqueue_t *q)
{
    assert(q);
    assert(((uintptr_t)&q->sentinel & UQUEUE_STAMP_MASK) == 0
           && "sentinel node must be stamp-aligned");

    /* sentinel: next = NULL with stamp 0 */
    atomic_store_explicit(&q->sentinel.next, sp_encode(NULL, 0),
                          memory_order_relaxed);

    uintptr_t s = sp_encode(&q->sentinel, 0);
    atomic_store_explicit(&q->head, s, memory_order_relaxed);
    atomic_store_explicit(&q->tail, s, memory_order_relaxed);
}

/*
 * uqueue_enq — non-blocking enqueue.
 *
 * The caller supplies a pre-allocated, stamp-aligned node. The node's
 * prior stamp is preserved to avoid reusing the same stamp on the same
 * slot, reducing ABA probability. The node's data field is written
 * before the node is linked into the queue via a seq_cst CAS so that
 * any thread observing the updated next pointer is guaranteed to see
 * the data write.
 */
void uqueue_enq(uqueue_t *q, uqueue_node_t *node, void *data)
{
    assert(q && node);
    assert(((uintptr_t)node & UQUEUE_STAMP_MASK) == 0
           && "node must be stamp-aligned (128-byte)");

    node->data = data;

    /* Preserve the old stamp in node->next to avoid immediate ABA reuse. */
    uint8_t old_stamp;
    sp_get_rlx(&node->next, &old_stamp);
    atomic_store_explicit(&node->next,
                          sp_encode(NULL, old_stamp),
                          memory_order_seq_cst);

    for (;;) {
        uint8_t l_stamp, n_stamp, cur_stamp;
        uqueue_node_t *last = sp_get(&q->tail, &l_stamp);
        uqueue_node_t *next = sp_get(&last->next, &n_stamp);

        if (last != sp_get(&q->tail, &cur_stamp) || cur_stamp != l_stamp)
            continue;

        if (next == NULL) {
            /* Try to link the new node at the tail's next. */
            if (sp_cmpxchg(&last->next, next, n_stamp,
                           node, (uint8_t)(n_stamp + 1))) {
                /* Swing tail forward; OK if another thread does it first. */
                sp_cmpxchg(&q->tail, last, l_stamp,
                           node, (uint8_t)(l_stamp + 1));
                return;
            }
        } else {
            /* Tail is lagging; help swing it forward. */
            sp_cmpxchg(&q->tail, last, l_stamp,
                       next, (uint8_t)(l_stamp + 1));
        }
    }
}

/*
 * uqueue_deq — non-blocking dequeue.
 *
 * Returns the data pointer of the dequeued element, or NULL if the
 * queue is empty. On a successful dequeue, the old sentinel is passed
 * to the reclaim callback so the caller can recycle it.
 *
 * Data is extracted from next->data BEFORE the head CAS so that the
 * node cannot be freed by another concurrent dequeuer between the
 * data read and the CAS.
 *
 * Memory ordering note on the first->next read (line marked BUG):
 *   The enqueuer writes node->data (a plain store) and then links the
 *   node via a seq_cst CAS on last->next. For the dequeuer to observe
 *   a consistent node->data, the read of first->next must synchronize
 *   with the enqueuer's CAS, establishing a happens-before edge from
 *   the data write to the data read. A seq_cst load accomplishes this.
 *   The relaxed load used below does not create a synchronizes-with
 *   relation; under a weak memory model the dequeuer may therefore
 *   observe a stale (possibly NULL or uninitialised) data value even
 *   after successfully reading the correct next pointer.
 */
void *uqueue_deq(uqueue_t *q, uqueue_reclaim_t reclaim, void *arg)
{
    assert(q);
    for (;;) {
        uint8_t f_stamp, l_stamp, n_stamp, chk_stamp;
        uqueue_node_t *first = sp_get(&q->head, &f_stamp);
        uqueue_node_t *last  = sp_get(&q->tail, &l_stamp);

        /*
         * BUG: sp_get_rlx instead of sp_get breaks the HB chain.
         *
         * The enqueuer's seq_cst CAS on last->next (= first->next when
         * queue has one element) synchronizes-with a seq_cst load of the
         * same location. A relaxed load carries no such guarantee: even if
         * the pointer value is correct, the dequeuer has no happens-before
         * relationship with the enqueuer's write to node->data, so the
         * subsequent plain read `next->data` may observe a stale value.
         */
        uqueue_node_t *next  = sp_get_rlx(&first->next, &n_stamp);

        if (first != sp_get(&q->head, &chk_stamp) || chk_stamp != f_stamp)
            continue;

        if (first == last) {
            if (next == NULL)
                return NULL;   /* empty */
            /* Tail is lagging; help it forward. */
            sp_cmpxchg(&q->tail, last, l_stamp,
                       next, (uint8_t)(l_stamp + 1));
            continue;
        }

        /* Read data before the head CAS to avoid a use-after-free. */
        void *data = next->data;

        if (sp_cmpxchg(&q->head, first, f_stamp,
                       next, (uint8_t)(f_stamp + 1))) {
            if (reclaim && first != &q->sentinel)
                reclaim(first, arg);
            return data;
        }
    }
}
