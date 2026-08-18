/* Generated deterministically from FM-Agent Concurrent Protocol IR. */
/* Protocol: counter_publication */
#include <assert.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdatomic.h>

static atomic_uint counter;
static atomic_bool ready;
static pthread_t protocol_thread_producer_thread;

static void *protocol_entry_producer_thread(void *unused);

static void *
protocol_entry_producer_thread(void *unused) {
	(void)unused;
	bool pending = true;

	/* FM_EVENT: increment_counter */
	if (pending) {
		(void)atomic_fetch_add_explicit(&counter, 1, memory_order_relaxed);
	}

	/* FM_EVENT: clear_pending */
	pending = false;

	/* FM_EVENT: repeat_increment */
	if (pending) {
		(void)atomic_fetch_add_explicit(&counter, 1, memory_order_relaxed);
	}

	/* FM_EVENT: publish_ready */
	atomic_store_explicit(&ready, true, memory_order_release);

	return NULL;
}

int
main(void) {
	atomic_init(&counter, 0);
	atomic_init(&ready, false);

	/* FM_EVENT: create_producer */
	assert(pthread_create(&protocol_thread_producer_thread, NULL, protocol_entry_producer_thread, NULL) == 0);

	/* FM_EVENT: wait_ready */
	while (atomic_load_explicit(&ready, memory_order_acquire) != true) {
	}

	/* FM_EVENT: read_counter */
	unsigned observed_counter = atomic_load_explicit(&counter, memory_order_relaxed);

	/* FM_EVENT: assert_counter */
	assert((observed_counter == 1));

	/* FM_EVENT: join_producer */
	assert(pthread_join(protocol_thread_producer_thread, NULL) == 0);

	return 0;
}
