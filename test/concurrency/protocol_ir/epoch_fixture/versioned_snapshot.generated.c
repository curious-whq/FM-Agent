/* Generated deterministically from FM-Agent Concurrent Protocol IR. */
/* Protocol: versioned_snapshot_retirement */
#include <assert.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdatomic.h>

enum protocol_value {
	PROTOCOL_VALUE_NEW_VALUE = 0,
	PROTOCOL_VALUE_OLD_VALUE = 1
};

static atomic_int version;
static atomic_int announcement;
static atomic_int published;
static int old_payload;
static int new_payload;
static pthread_t protocol_thread_reader_thread;
static pthread_t protocol_thread_writer_thread;

static void *protocol_entry_reader_thread(void *unused);
static void *protocol_entry_writer_thread(void *unused);

static void *
protocol_entry_reader_thread(void *unused) {
	(void)unused;

	/* FM_EVENT: reader_load_version */
	int observed_version = atomic_load_explicit(&version, memory_order_seq_cst);

	/* FM_EVENT: reader_announce */
	atomic_store_explicit(&announcement, observed_version, memory_order_seq_cst);

	/* FM_EVENT: reader_confirm_version */
	int confirmed_version = atomic_load_explicit(&version, memory_order_seq_cst);

	/* FM_EVENT: reader_correct_announcement */
	if (observed_version != confirmed_version) {
		atomic_store_explicit(&announcement, confirmed_version, memory_order_seq_cst);
	}

	/* FM_EVENT: reader_load_published */
	int selected_value = atomic_load_explicit(&published, memory_order_consume);

	/* FM_EVENT: reader_assert_old */
	if (selected_value == PROTOCOL_VALUE_OLD_VALUE) {
		assert((old_payload == 8));
	}

	/* FM_EVENT: reader_assert_new */
	if (selected_value == PROTOCOL_VALUE_NEW_VALUE) {
		assert((new_payload == 8));
	}

	/* FM_EVENT: reader_quiescent */
	atomic_store_explicit(&announcement, -1, memory_order_seq_cst);

	return NULL;
}

static void *
protocol_entry_writer_thread(void *unused) {
	(void)unused;

	/* FM_EVENT: writer_initialize */
	new_payload = 8;

	/* FM_EVENT: writer_publish */
	atomic_store_explicit(&published, PROTOCOL_VALUE_NEW_VALUE, memory_order_release);

	/* FM_EVENT: writer_advance_version */
	int retired_version = atomic_fetch_add_explicit(&version, 1, memory_order_seq_cst);

	/* FM_EVENT: writer_wait_quiescent */
	while (!(atomic_load_explicit(&announcement, memory_order_seq_cst) != retired_version)) {
	}

	/* FM_EVENT: writer_retire_old */
	old_payload = 0;

	return NULL;
}

int
main(void) {
	atomic_init(&version, 0);
	atomic_init(&announcement, -1);
	atomic_init(&published, PROTOCOL_VALUE_OLD_VALUE);
	old_payload = 8;
	new_payload = 0;

	/* FM_EVENT: create_reader */
	assert(pthread_create(&protocol_thread_reader_thread, NULL, protocol_entry_reader_thread, NULL) == 0);

	/* FM_EVENT: create_writer */
	assert(pthread_create(&protocol_thread_writer_thread, NULL, protocol_entry_writer_thread, NULL) == 0);

	/* FM_EVENT: join_reader */
	assert(pthread_join(protocol_thread_reader_thread, NULL) == 0);

	/* FM_EVENT: join_writer */
	assert(pthread_join(protocol_thread_writer_thread, NULL) == 0);

	/* FM_EVENT: assert_new_ready */
	assert((new_payload == 8));

	/* FM_EVENT: assert_old_retired */
	assert((old_payload == 0));

	return 0;
}
