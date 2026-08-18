/* jemalloc lifecycle/cleanup protocol model (function under test).
 *
 * Model of idempotent membership cleanup: the cleanup path must unregister
 * exactly once even when multiple threads race to clean the same resource
 * (cf. jemalloc background-thread / arena reset lifecycle paths). The
 * CAS-guarded flag makes the unregister idempotent; membership_count is the
 * shared refcount; unregister_calls counts successful unregisters.
 */

#include <stdatomic.h>
#include <stdbool.h>

static atomic_uint membership_count;
static atomic_bool unregistered;
static atomic_uint unregister_calls;

void
cleanup_init(void) {
	atomic_init(&membership_count, 1);
	atomic_init(&unregistered, false);
	atomic_init(&unregister_calls, 0);
}

/* Idempotent unregister: exactly one caller wins the CAS and decrements. */
bool
unregister_once(void) {
	bool expected = false;
	if (atomic_compare_exchange_strong_explicit(&unregistered, &expected, true,
	    memory_order_acq_rel, memory_order_acquire)) {
		atomic_fetch_sub_explicit(&membership_count, 1, memory_order_relaxed);
		atomic_fetch_add_explicit(&unregister_calls, 1, memory_order_relaxed);
		return true;
	}
	return false;
}

unsigned
cleanup_count(void) {
	return atomic_load_explicit(&membership_count, memory_order_relaxed);
}

unsigned
cleanup_calls(void) {
	return atomic_load_explicit(&unregister_calls, memory_order_relaxed);
}
