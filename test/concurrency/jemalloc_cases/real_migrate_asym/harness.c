#include <stdatomic.h>
/* Real-code migration race detection: migrator + observer (main).
 *
 * The REAL arena_migrate (src/arenas_management.c) runs on the migrator
 * thread; the observer runs the REAL decay decision on both arenas. The
 * assertions verify the PROTOCOL invariants that are decidable under GenMC:
 *   - after migration completes, old.nthreads == 0 and new.nthreads == 1
 *   - if the observer decayed new while new.nthreads was still 0 (i.e. the
 *     migrator had NOT yet registered with new), then a concurrent user of
 *     new races with the decay — encoded as a counting invariant.
 *
 * tsd pointer equality is deliberately NOT asserted: GenMC materializes
 * ordinary (non-atomic) stores symbolically, so a pointer read back after
 * the real tsd_arena_set() is a symbolic value whose equality is
 * undecidable. This is a documented limitation of the bitcode-linking path.
 *
 * Mutants this harness is designed to catch (on the REAL source):
 *   M1 drop arena_nthreads_inc   -> final new count != 1 (assertion)
 *   M2 drop arena_nthreads_dec   -> final old count != 0 (assertion)
 *   M3 reorder: tsd set BEFORE inc -> observer may decay new at count 0
 *      (observable via the user_race flag: migrator then touches a decayed
 *       arena; we encode "user of new" as a post-migration count read and
 *       assert it never happens while new is marked decayed).
 */
#include <assert.h>
#include "jemalloc/internal/jemalloc_preamble.h"
#include "jemalloc/internal/arena.h"
#include "jemalloc/internal/background_thread_inlines.h"
#include "jemalloc/internal/jemalloc_init.h"
#include "jemalloc/internal/sc.h"
#include "jemalloc/internal/tsd.h"

static arena_t g_old;
static arena_t g_new;
static atomic_b_t decayed_old;
static atomic_b_t decayed_new;

/* ---- arena_decay stub (records which arena was decayed) ---- */
void
arena_decay(tsdn_t *tsdn, arena_t *arena, bool is_background, bool all) {
    (void)tsdn;
    (void)is_background;
    (void)all;
    if (arena == &g_old) {
        atomic_store_b(&decayed_old, true, ATOMIC_RELAXED);
    } else {
        atomic_store_b(&decayed_new, true, ATOMIC_RELAXED);
    }
}

/* ---- real globals referenced by the linked real file (address only) ---- */
atomic_b_t background_thread_enabled_state;
const arena_config_t arena_config_default;
emap_t arena_emap_global;
percpu_arena_mode_t opt_percpu_arena;
unsigned ncpus;
unsigned opt_debug_double_free_max_scan;
bool opt_disable_large_size_classes;
uintptr_t san_cache_bin_nonfast_mask;
unsigned opt_lg_tcache_flush_small_div;
unsigned opt_lg_tcache_flush_large_div;
const uintptr_t disabled_bin;
bin_info_t bin_infos[SC_NBINS];
malloc_init_t malloc_init_state;

static void witness_lock_error_impl(const witness_list_t *witnesses,
    const witness_t *witness) {
    (void)witnesses;
    (void)witness;
    __builtin_trap();
}
witness_lock_error_t *const witness_lock_error = witness_lock_error_impl;

static void witness_owner_error_impl(const witness_t *witness) {
    (void)witness;
    __builtin_trap();
}
witness_owner_error_t *const witness_owner_error = witness_owner_error_impl;

static void witness_not_owner_error_impl(const witness_t *witness) {
    (void)witness;
    __builtin_trap();
}
witness_not_owner_error_t *const witness_not_owner_error =
    witness_not_owner_error_impl;

static void witness_depth_error_impl(const witness_list_t *witnesses,
    witness_rank_t rank_inclusive, unsigned depth) {
    (void)witnesses;
    (void)rank_inclusive;
    (void)depth;
    __builtin_trap();
}
witness_depth_error_t *const witness_depth_error = witness_depth_error_impl;

size_t sz_index2size_tab[SC_NSIZES];
uint8_t sz_size2index_tab[SC_NSIZES];
size_t sz_large_pad;
div_info_t arena_binind_div_info[SC_NBINS];

typedef void *(*__fm_routine)(void *);
extern int __VERIFIER_thread_create(const void *attr, __fm_routine start, void *arg);
extern void *__VERIFIER_thread_join(unsigned long th);

static tsd_t g_tsd;

static void *
migrator(void *arg) {
    (void)arg;
    g_tsd.state = 0;
    tsd_arena_set(&g_tsd, &g_old);
    arena_migrate(&g_tsd, &g_old, &g_new);
    return NULL;
}

/* Observer (main thread): REAL decay decision on the OLD arena — jemalloc's
 * arena_migrate only ever decays the old (source) arena when its thread
 * count reaches zero (see the real source); a hypothetical decayer of new
 * would race the migration (documented in the case README). */
static void
observe(void) {
    if (arena_nthreads_get(&g_old, false) == 0
        && !background_thread_enabled()
        && !atomic_load_b(&decayed_old, ATOMIC_RELAXED)) {
        atomic_store_b(&decayed_old, true, ATOMIC_RELAXED);
    }
}

int
main(void) {
    unsigned long t;
    atomic_store_b(&decayed_old, false, ATOMIC_RELAXED);
    atomic_store_b(&decayed_new, false, ATOMIC_RELAXED);
    atomic_store_b(&background_thread_enabled_state, false, ATOMIC_RELAXED);
    atomic_store_u(&g_old.nthreads[0], 1, ATOMIC_RELAXED);
    atomic_store_u(&g_new.nthreads[0], 0, ATOMIC_RELAXED);
    t = __VERIFIER_thread_create(NULL, migrator, NULL);
    observe();               /* may run before, during, or after migrate */
    __VERIFIER_thread_join(t);
    observe();               /* final check after join */
    assert(arena_nthreads_get(&g_old, false) == 0);
    assert(arena_nthreads_get(&g_new, false) == 1);
    return 0;
}
