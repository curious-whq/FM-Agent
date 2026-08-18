/* Generated deterministically from FM-Agent Concurrent Protocol IR. */
/* Protocol: compare_exchange_retry */
#include <assert.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdatomic.h>

enum protocol_value {
	PROTOCOL_VALUE_EMPTY = 0,
	PROTOCOL_VALUE_OBSERVER_VALUE = 1,
	PROTOCOL_VALUE_PRODUCER_VALUE = 2
};

static atomic_int slot;
static pthread_t protocol_thread_producer_thread;

static void *protocol_entry_producer_thread(void *unused);

static void *
protocol_entry_producer_thread(void *unused) {
	(void)unused;

	/* FM_EVENT: producer_exchange */
	int protocol_expected_producer_exchange = PROTOCOL_VALUE_EMPTY;
	while (!atomic_compare_exchange_weak_explicit(&slot, &protocol_expected_producer_exchange, PROTOCOL_VALUE_PRODUCER_VALUE, memory_order_release, memory_order_relaxed)) {
	}

	return NULL;
}

int
main(void) {
	atomic_init(&slot, PROTOCOL_VALUE_EMPTY);

	/* FM_EVENT: create_producer */
	assert(pthread_create(&protocol_thread_producer_thread, NULL, protocol_entry_producer_thread, NULL) == 0);

	/* FM_EVENT: observer_exchange */
	int protocol_expected_observer_exchange = PROTOCOL_VALUE_EMPTY;
	while (!atomic_compare_exchange_weak_explicit(&slot, &protocol_expected_observer_exchange, PROTOCOL_VALUE_OBSERVER_VALUE, memory_order_release, memory_order_relaxed)) {
	}

	/* FM_EVENT: join_producer */
	assert(pthread_join(protocol_thread_producer_thread, NULL) == 0);

	/* FM_EVENT: read_slot */
	int observed_slot = atomic_load_explicit(&slot, memory_order_acquire);

	/* FM_EVENT: assert_slot */
	assert(((observed_slot == PROTOCOL_VALUE_OBSERVER_VALUE) || (observed_slot == PROTOCOL_VALUE_PRODUCER_VALUE)));

	return 0;
}
