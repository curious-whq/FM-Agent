/* Drive the REAL arena_migrate() from src/arenas_management.c under GenMC,
 * via bitcode linking. The executed path is 100% real jemalloc source:
 *   - arena_migrate body (src/arenas_management.c, linked in)
 *   - arena_nthreads_dec/inc/get (src/arena.c, verbatim, linked in)
 *   - tsd_arena_set (real inline via tsd.h macros)
 *   - background_thread_enabled (real inline)
 * arena_decay() is stubbed to a flag (the purge action itself is abstracted);
 * unreferenced globals referenced by other functions in the linked file are
 * stubbed with plain ints (never executed, only address-resolved).
 */
#include <assert.h>
#include "jemalloc/internal/jemalloc_preamble.h"
#include "jemalloc/internal/arena.h"
#include "jemalloc/internal/background_thread_inlines.h"
#include "jemalloc/internal/jemalloc_init.h"
#include "jemalloc/internal/sc.h"
#include "jemalloc/internal/tsd.h"

/* ---- arena_decay stub (records the real decision) ---- */
static atomic_b_t decayed;

void
arena_decay(tsdn_t *tsdn, arena_t *arena, bool is_background, bool all) {
    (void)tsdn;
    (void)arena;
    (void)is_background;
    (void)all;
    atomic_store_b(&decayed, true, ATOMIC_RELAXED);
}

/* ---- real globals the linked arenas_management.c references (never
 * executed on this path; address resolution only) — types match the real
 * extern declarations from the headers above. ---- */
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

/* witness_depth_error is a JET_MUTABLE function-pointer global referenced by
 * witness assertions (never triggered on this path). */
/* witness error hooks (JET_MUTABLE function pointers, never triggered). */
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

/* size-class tables referenced via tcache_max_get inline chain. */
size_t sz_index2size_tab[SC_NSIZES];
uint8_t sz_size2index_tab[SC_NSIZES];
size_t sz_large_pad;
div_info_t arena_binind_div_info[SC_NBINS];

/* GenMC thread API (declared manually to avoid runtime header clashes). */
typedef void *(*__fm_routine)(void *);
extern int __VERIFIER_thread_create(const void *attr, __fm_routine start, void *arg);
extern void *__VERIFIER_thread_join(unsigned long th);

static arena_t g_old;
static arena_t g_new;
static tsd_t g_tsd[2];

static void *
migrator(void *arg) {
    unsigned idx = (unsigned)(unsigned long)arg;
    tsd_t *tsd = &g_tsd[idx];
    tsd_arena_set(tsd, &g_old);
    arena_migrate(tsd, &g_old, &g_new);
    /* After migration the tsd must point at the new arena. */
    assert(tsd_arena_get(tsd) == &g_new);
    /* If the old arena was decayed, using it through a stale tsd is UAF. */
    if (atomic_load_b(&decayed, ATOMIC_RELAXED)) {
        assert(tsd_arena_get(tsd) != &g_old);
    }
    return NULL;
}

int
main(void) {
    unsigned long t0, t1;
    atomic_store_b(&decayed, false, ATOMIC_RELAXED);
    atomic_store_b(&background_thread_enabled_state, false, ATOMIC_RELAXED);
    atomic_store_u(&g_old.nthreads[0], 2, ATOMIC_RELAXED);
    atomic_store_u(&g_new.nthreads[0], 0, ATOMIC_RELAXED);
    t0 = __VERIFIER_thread_create(NULL, migrator, (void *)(unsigned long)0);
    t1 = __VERIFIER_thread_create(NULL, migrator, (void *)(unsigned long)1);
    __VERIFIER_thread_join(t0);
    __VERIFIER_thread_join(t1);
    assert(arena_nthreads_get(&g_old, false) == 0);
    assert(arena_nthreads_get(&g_new, false) == 2);
    return 0;
}
