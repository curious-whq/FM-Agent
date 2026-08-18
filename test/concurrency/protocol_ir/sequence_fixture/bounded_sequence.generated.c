/* Generated deterministically from FM-Agent Concurrent Protocol IR. */
/* Protocol: bounded_sequence_competition */
#include <assert.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdatomic.h>

#define PROTOCOL_SEQUENCE_CAPACITY 4
#define PROTOCOL_SEQUENCE_BASE 5
typedef struct protocol_sequence {
	int items[PROTOCOL_SEQUENCE_CAPACITY];
	unsigned length;
} protocol_sequence_t;

static bool
protocol_sequence_contains(const protocol_sequence_t *sequence, int value) {
	for (unsigned i = 0; i < sequence->length; i++) {
		if (sequence->items[i] == value) {
			return true;
		}
	}
	return false;
}

static bool
protocol_sequence_all_unique(const protocol_sequence_t *sequence) {
	for (unsigned i = 0; i < sequence->length; i++) {
		for (unsigned j = i + 1; j < sequence->length; j++) {
			if (sequence->items[i] == sequence->items[j]) {
				return false;
			}
		}
	}
	return true;
}

static bool
protocol_sequence_before(const protocol_sequence_t *sequence, int first, int second) {
	int first_index = -1;
	int second_index = -1;
	for (unsigned i = 0; i < sequence->length; i++) {
		if (sequence->items[i] == first && first_index < 0) {
			first_index = (int)i;
		}
		if (sequence->items[i] == second && second_index < 0) {
			second_index = (int)i;
		}
	}
	return first_index >= 0 && second_index >= 0 && first_index < second_index;
}

enum protocol_value {
	PROTOCOL_VALUE_OBSERVER_FIRST = 0,
	PROTOCOL_VALUE_OBSERVER_SECOND = 1,
	PROTOCOL_VALUE_PRODUCER_FIRST = 2,
	PROTOCOL_VALUE_PRODUCER_SECOND = 3
};

static atomic_uint pending;
static protocol_sequence_t consumed;
static pthread_t protocol_thread_producer_thread;

static void *protocol_entry_producer_thread(void *unused);

static void *
protocol_entry_producer_thread(void *unused) {
	(void)unused;

	/* FM_EVENT: producer_prepend_first */
	unsigned protocol_expected_producer_prepend_first = 0;
	unsigned protocol_desired_producer_prepend_first = protocol_expected_producer_prepend_first * PROTOCOL_SEQUENCE_BASE + (unsigned)(PROTOCOL_VALUE_PRODUCER_FIRST + 1);
	while (!atomic_compare_exchange_weak_explicit(&pending, &protocol_expected_producer_prepend_first, protocol_desired_producer_prepend_first, memory_order_release, memory_order_relaxed)) {
		protocol_desired_producer_prepend_first = protocol_expected_producer_prepend_first * PROTOCOL_SEQUENCE_BASE + (unsigned)(PROTOCOL_VALUE_PRODUCER_FIRST + 1);
	}

	/* FM_EVENT: producer_prepend_second */
	unsigned protocol_expected_producer_prepend_second = 0;
	unsigned protocol_desired_producer_prepend_second = protocol_expected_producer_prepend_second * PROTOCOL_SEQUENCE_BASE + (unsigned)(PROTOCOL_VALUE_PRODUCER_SECOND + 1);
	while (!atomic_compare_exchange_weak_explicit(&pending, &protocol_expected_producer_prepend_second, protocol_desired_producer_prepend_second, memory_order_release, memory_order_relaxed)) {
		protocol_desired_producer_prepend_second = protocol_expected_producer_prepend_second * PROTOCOL_SEQUENCE_BASE + (unsigned)(PROTOCOL_VALUE_PRODUCER_SECOND + 1);
	}

	return NULL;
}

int
main(void) {
	atomic_init(&pending, 0);
	consumed.length = 0;

	/* FM_EVENT: create_producer */
	assert(pthread_create(&protocol_thread_producer_thread, NULL, protocol_entry_producer_thread, NULL) == 0);

	/* FM_EVENT: observer_prepend_first */
	unsigned protocol_expected_observer_prepend_first = 0;
	unsigned protocol_desired_observer_prepend_first = protocol_expected_observer_prepend_first * PROTOCOL_SEQUENCE_BASE + (unsigned)(PROTOCOL_VALUE_OBSERVER_FIRST + 1);
	while (!atomic_compare_exchange_weak_explicit(&pending, &protocol_expected_observer_prepend_first, protocol_desired_observer_prepend_first, memory_order_release, memory_order_relaxed)) {
		protocol_desired_observer_prepend_first = protocol_expected_observer_prepend_first * PROTOCOL_SEQUENCE_BASE + (unsigned)(PROTOCOL_VALUE_OBSERVER_FIRST + 1);
	}

	/* FM_EVENT: observer_prepend_second */
	unsigned protocol_expected_observer_prepend_second = 0;
	unsigned protocol_desired_observer_prepend_second = protocol_expected_observer_prepend_second * PROTOCOL_SEQUENCE_BASE + (unsigned)(PROTOCOL_VALUE_OBSERVER_SECOND + 1);
	while (!atomic_compare_exchange_weak_explicit(&pending, &protocol_expected_observer_prepend_second, protocol_desired_observer_prepend_second, memory_order_release, memory_order_relaxed)) {
		protocol_desired_observer_prepend_second = protocol_expected_observer_prepend_second * PROTOCOL_SEQUENCE_BASE + (unsigned)(PROTOCOL_VALUE_OBSERVER_SECOND + 1);
	}

	/* FM_EVENT: join_producer */
	assert(pthread_join(protocol_thread_producer_thread, NULL) == 0);

	/* FM_EVENT: drain_pending */
	unsigned protocol_encoded_drain_pending = atomic_exchange_explicit(&pending, 0, memory_order_acquire);
	int protocol_reversed_drain_pending[PROTOCOL_SEQUENCE_CAPACITY];
	unsigned protocol_count_drain_pending = 0;
	while (protocol_encoded_drain_pending != 0) {
		assert(protocol_count_drain_pending < PROTOCOL_SEQUENCE_CAPACITY);
		protocol_reversed_drain_pending[protocol_count_drain_pending++] = (int)(protocol_encoded_drain_pending % PROTOCOL_SEQUENCE_BASE) - 1;
		protocol_encoded_drain_pending /= PROTOCOL_SEQUENCE_BASE;
	}
	while (protocol_count_drain_pending > 0) {
		assert(consumed.length < PROTOCOL_SEQUENCE_CAPACITY);
		consumed.items[consumed.length++] = protocol_reversed_drain_pending[--protocol_count_drain_pending];
	}

	/* FM_EVENT: assert_sequence */
	assert(((consumed.length == 4) && protocol_sequence_all_unique(&consumed) && protocol_sequence_contains(&consumed, PROTOCOL_VALUE_OBSERVER_FIRST) && protocol_sequence_contains(&consumed, PROTOCOL_VALUE_OBSERVER_SECOND) && protocol_sequence_contains(&consumed, PROTOCOL_VALUE_PRODUCER_FIRST) && protocol_sequence_contains(&consumed, PROTOCOL_VALUE_PRODUCER_SECOND) && protocol_sequence_before(&consumed, PROTOCOL_VALUE_OBSERVER_FIRST, PROTOCOL_VALUE_OBSERVER_SECOND) && protocol_sequence_before(&consumed, PROTOCOL_VALUE_PRODUCER_FIRST, PROTOCOL_VALUE_PRODUCER_SECOND)));

	return 0;
}
