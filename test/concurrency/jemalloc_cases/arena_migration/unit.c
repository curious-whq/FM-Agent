/* jemalloc arena-migration protocol model (function under test).
 *
 * Faithful to the real jemalloc migration protocol (src/arenas_management.c,
 * test/unit/arenas_management.c):
 *   - arena_nthreads_dec / arena_nthreads_inc: relaxed atomic accounting
 *   - tsd arena reassociation (worker-local owner update)
 *   - migrate_done: release publication of the completed migration
 *   - migrate_go_exit: release permission for the worker to return
 */

#include <stdatomic.h>
#include <stdbool.h>

enum arena_id {
	ARENA_OLD = 1,
	ARENA_NEW = 2,
};

static atomic_uint old_nthreads;
static atomic_uint new_nthreads;
static int tsd_arena;
static atomic_bool migrate_done;
static atomic_bool migrate_go_exit;

void
arena_model_init(void) {
	atomic_init(&old_nthreads, 1);
	atomic_init(&new_nthreads, 0);
	tsd_arena = ARENA_OLD;
	atomic_init(&migrate_done, false);
	atomic_init(&migrate_go_exit, false);
}

void
arena_nthreads_dec(void) {
	atomic_fetch_sub_explicit(&old_nthreads, 1, memory_order_relaxed);
}

void
arena_nthreads_inc(void) {
	atomic_fetch_add_explicit(&new_nthreads, 1, memory_order_relaxed);
}

/* The worker migrates: transfer nthreads accounting, reassociate tsd, then
 * publish completion (release) so observers may rely on the new state. */
void
arena_migrate(void) {
	arena_nthreads_dec();
	arena_nthreads_inc();
	tsd_arena = ARENA_NEW;
	atomic_store_explicit(&migrate_done, true, memory_order_release);
}

bool
migrate_done_flag(void) {
	return atomic_load_explicit(&migrate_done, memory_order_acquire);
}

/* Observer grants exit permission after it has validated the new state. */
void
arena_migrate_finish(void) {
	atomic_store_explicit(&migrate_go_exit, true, memory_order_release);
}

bool
migrate_should_exit(void) {
	return atomic_load_explicit(&migrate_go_exit, memory_order_acquire);
}

unsigned
arena_old_count(void) {
	return atomic_load_explicit(&old_nthreads, memory_order_relaxed);
}

unsigned
arena_new_count(void) {
	return atomic_load_explicit(&new_nthreads, memory_order_relaxed);
}

int
arena_tsd_value(void) {
	return tsd_arena;
}
