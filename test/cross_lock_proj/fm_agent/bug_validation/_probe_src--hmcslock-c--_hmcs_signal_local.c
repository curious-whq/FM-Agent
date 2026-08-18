#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>

/*
 * Minimal model of the _hmcs_signal_local relaxed-spin bug.
 *
 * T_setup writes a non-atomic payload, then publishes via a release
 * store (modelling the enqueuer in _hmcs_acquire_real who stores to
 * pred->next with memory_order_release after initialising the qnode).
 *
 * T_signal spins on the publication variable with a relaxed load
 * (BUG — the spec requires memory_order_acquire), then does a
 * release store to a second variable (modelling the store to
 * succ->status in _hmcs_signal_local).
 *
 * T_succ spins on the second variable with an acquire load, then
 * reads the non-atomic payload written by T_setup.
 *
 * With a correct acquire spin in T_signal, T_succ must see the
 * payload.  With the relaxed spin, the transitive happens-before
 * chain is broken and T_succ may read a stale value.                */

_Atomic uintptr_t g_publish = 0;   /* like qnode->next                    */
_Atomic uint64_t  g_status  = 0;   /* like succ->status                    */
int               g_payload = 0;   /* non-atomic successor state           */


void *thread_setup(void *arg)
{
    (void)arg;

    g_payload = 42;

    /* the status field is already zero from global init — we skip an
     * explicit relaxed store to avoid the IPR unordered-write warning */

    atomic_store_explicit(&g_publish, 1, memory_order_release);
    return NULL;
}


void *thread_signal(void *arg)
{
    (void)arg;

    /* BUG: relaxed load — should be memory_order_acquire */
    uintptr_t val;
    do {
        val = atomic_load_explicit(&g_publish, memory_order_relaxed);
    } while (val == 0);

    atomic_store_explicit(&g_status, 1, memory_order_release);
    return NULL;
}


void *thread_succ(void *arg)
{
    (void)arg;

    uint64_t s;
    do {
        s = atomic_load_explicit(&g_status, memory_order_acquire);
    } while (s == 0);

    assert(g_payload == 42);
    return NULL;
}


int main(void)
{
    pthread_t t_setup, t_signal, t_succ;
    pthread_create(&t_setup,  NULL, thread_setup,  NULL);
    pthread_create(&t_signal, NULL, thread_signal, NULL);
    pthread_create(&t_succ,   NULL, thread_succ,   NULL);
    pthread_join(t_setup,  NULL);
    pthread_join(t_signal, NULL);
    pthread_join(t_succ,   NULL);
    return 0;
}
