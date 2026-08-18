/* jemalloc tcache-to-shared transfer protocol model (function under test).
 *
 * Model of a cache-to-shared publication: the producer fills a bounded slot
 * array (tcache-style) and publishes the fill count with a release store;
 * the consumer reads the count with an acquire load before touching the
 * slots. This is the publication/consumption discipline that real tcache
 * handoff relies on (cf. include/jemalloc/internal/atomic.h release/acquire
 * helpers used across the allocation fast path).
 */

#include <stdatomic.h>

#define TCACHE_CAP 4

static int tcache_slots[TCACHE_CAP];
static atomic_uint tcache_fill;

void
tcache_init(void) {
	for (int i = 0; i < TCACHE_CAP; i++) {
		tcache_slots[i] = 0;
	}
	atomic_init(&tcache_fill, 0);
}

/* Producer: fill all slots, then publish the count (release). */
void
tcache_publish(void) {
	for (int i = 0; i < TCACHE_CAP; i++) {
		tcache_slots[i] = i + 1;
	}
	atomic_store_explicit(&tcache_fill, TCACHE_CAP, memory_order_release);
}

/* Consumer gate: the publication has arrived (acquire). */
bool
tcache_fill_ready(void) {
	return atomic_load_explicit(&tcache_fill, memory_order_acquire) > 0;
}

/* Consumer: acquire the count, then drain that many slots. */
unsigned
tcache_drain_sum(void) {
	unsigned n = atomic_load_explicit(&tcache_fill, memory_order_acquire);
	unsigned sum = 0;
	for (unsigned i = 0; i < n; i++) {
		sum += (unsigned)tcache_slots[i];
	}
	return sum;
}
