/* Lightweight scheduling-injection library for real-code concurrency tests.
 *
 * Loaded via LD_PRELOAD, it intercepts pthread synchronization primitives
 * and forces the scheduler to switch threads at those points, so a real
 * (normally compiled and linked) concurrent library is exercised across many
 * interleavings without GenMC's self-contained-TU constraints.
 *
 * Strategy knobs (environment variables):
 *   FM_SCHED_MODE   = roundrobin | random | none   (default roundrobin)
 *   FM_SCHED_SEED   = integer seed for `random` mode (default 1)
 *   FM_SCHED_YIELD  = 1 (default) to sched_yield() at each intercepted call
 *   FM_SCHED_NANO   = optional fixed nanosleep (e.g. "1000") instead of yield
 *
 * Intercepted: pthread_mutex_lock/trylock/unlock, pthread_cond_wait/signal/
 * broadcast, pthread_rwlock_* and pthread_barrier_wait. Thread creation and
 * join pass through (the driver spawns the threads; we only add switch
 * points).
 *
 * Build:  gcc -shared -fPIC -O2 -o libfmsched.so sched_inject.c -lpthread
 * Usage:  LD_PRELOAD=/path/libfmsched.so ./real_driver
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

typedef int (*mutex_fn)(pthread_mutex_t *);
typedef int (*mutex_try_fn)(pthread_mutex_t *);
typedef int (*cond_wait_fn)(pthread_cond_t *, pthread_mutex_t *);
typedef int (*cond_timedwait_fn)(pthread_cond_t *, pthread_mutex_t *,
                                 const struct timespec *);
typedef int (*cond_sig_fn)(pthread_cond_t *);
typedef int (*rwlock_fn)(pthread_rwlock_t *);
typedef int (*barrier_fn)(pthread_barrier_t *);

static mutex_fn real_mutex_lock;
static mutex_fn real_mutex_unlock;
static mutex_try_fn real_mutex_trylock;
static cond_wait_fn real_cond_wait;
static cond_timedwait_fn real_cond_timedwait;
static cond_sig_fn real_cond_signal;
static cond_sig_fn real_cond_broadcast;
static rwlock_fn real_rwlock_rdlock;
static rwlock_fn real_rwlock_wrlock;
static rwlock_fn real_rwlock_unlock;
static barrier_fn real_barrier_wait;

static unsigned long long fm_switch_count = 0;
static int fm_mode = 0;      /* 0=roundrobin 1=random 2=none 3=guided */
static unsigned fm_seed = 1;
static int fm_yield = 1;
static long fm_nano = 0;
/* Guided mode: intercept pthread_create to assign order-based ids (1st child
 * thread = 1, 2nd = 2, ...), then only yield on the thread whose assigned id
 * matches fm_guided_tid. Pushing that thread off the CPU at every sync point
 * reproduces the interleaving GenMC flagged (e.g. "thread 2 ran first"). */
static unsigned long fm_guided_tid = 0;
static pthread_t fm_child_ids[64];
static int fm_child_count = 0;
static int fm_affinity = 0; /* FM_SCHED_AFFINITY: bind child i to CPU (i % N) */
static pthread_mutex_t fm_id_lock = PTHREAD_MUTEX_INITIALIZER;

static void
fm_init(void) {
    static int inited = 0;
    if (inited) {
        return;
    }
    inited = 1;
    const char *mode = getenv("FM_SCHED_MODE");
    if (mode && strcmp(mode, "random") == 0) {
        fm_mode = 1;
    } else if (mode && strcmp(mode, "none") == 0) {
        fm_mode = 2;
    } else if (mode && strcmp(mode, "guided") == 0) {
        fm_mode = 3;
    }
    const char *seed = getenv("FM_SCHED_SEED");
    if (seed) {
        fm_seed = (unsigned)strtoul(seed, NULL, 10);
    }
    const char *yield = getenv("FM_SCHED_YIELD");
    if (yield && strcmp(yield, "0") == 0) {
        fm_yield = 0;
    }
    const char *nano = getenv("FM_SCHED_NANO");
    if (nano) {
        fm_nano = strtol(nano, NULL, 10);
    }
    const char *guided = getenv("FM_SCHED_GUIDED_TID");
    if (guided) {
        fm_guided_tid = strtoul(guided, NULL, 10);
    }
    const char *aff = getenv("FM_SCHED_AFFINITY");
    if (aff) {
        fm_affinity = (int)strtol(aff, NULL, 10);
    }
    real_mutex_lock = (mutex_fn)dlsym(RTLD_NEXT, "pthread_mutex_lock");
    real_mutex_unlock = (mutex_fn)dlsym(RTLD_NEXT, "pthread_mutex_unlock");
    real_mutex_trylock = (mutex_try_fn)dlsym(RTLD_NEXT, "pthread_mutex_trylock");
    real_cond_wait = (cond_wait_fn)dlsym(RTLD_NEXT, "pthread_cond_wait");
    real_cond_timedwait = (cond_timedwait_fn)dlsym(RTLD_NEXT, "pthread_cond_timedwait");
    real_cond_signal = (cond_sig_fn)dlsym(RTLD_NEXT, "pthread_cond_signal");
    real_cond_broadcast = (cond_sig_fn)dlsym(RTLD_NEXT, "pthread_cond_broadcast");
    real_rwlock_rdlock = (rwlock_fn)dlsym(RTLD_NEXT, "pthread_rwlock_rdlock");
    real_rwlock_wrlock = (rwlock_fn)dlsym(RTLD_NEXT, "pthread_rwlock_wrlock");
    real_rwlock_unlock = (rwlock_fn)dlsym(RTLD_NEXT, "pthread_rwlock_unlock");
    real_barrier_wait = (barrier_fn)dlsym(RTLD_NEXT, "pthread_barrier_wait");
}

static int
fm_assigned_id(pthread_t t) {
    for (int i = 0; i < fm_child_count; i++) {
        if (fm_child_ids[i] == t) {
            return i + 1;
        }
    }
    return 0; /* main thread */
}

static void
fm_switch(void) {
    if (fm_mode == 2) {
        return;
    }
    if (fm_mode == 3) {
        /* Guided: only act on the flagged thread (by creation order). */
        int tid = fm_assigned_id(pthread_self());
        if (tid != (int)fm_guided_tid) {
            return;
        }
        if (fm_nano > 0) {
            struct timespec ts;
            ts.tv_sec = fm_nano / 1000000000L;
            ts.tv_nsec = fm_nano % 1000000000L;
            nanosleep(&ts, NULL);
        } else if (fm_yield) {
            sched_yield();
        }
        return;
    }
    fm_switch_count++;
    if (fm_mode == 1) {
        /* Random mode: skip most switch points so the schedule is sparse. */
        unsigned r = (unsigned)(fm_switch_count * 1103515245u + fm_seed * 12345u);
        r ^= r >> 16;
        if ((r % 100) >= 30) {
            return;
        }
    }
    if (fm_nano > 0) {
        struct timespec ts;
        ts.tv_sec = fm_nano / 1000000000L;
        ts.tv_nsec = fm_nano % 1000000000L;
        nanosleep(&ts, NULL);
    } else if (fm_yield) {
        sched_yield();
    }
}

/* pthread_create interception: record creation order for guided mode. */
typedef int (*create_fn)(pthread_t *, const pthread_attr_t *,
                         void *(*)(void *), void *);

int
pthread_create(pthread_t *thread, const pthread_attr_t *attr,
               void *(*start_routine)(void *), void *arg) {
    fm_init();
    static create_fn real_create;
    if (!real_create) {
        real_create = (create_fn)dlsym(RTLD_NEXT, "pthread_create");
    }
    int ret = real_create(thread, attr, start_routine, arg);
    if (ret == 0 && thread && fm_child_count < 64) {
        pthread_mutex_lock(&fm_id_lock);
        if (fm_child_count < 64) {
            fm_child_ids[fm_child_count++] = *thread;
            if (fm_affinity > 0) {
                /* Bind the child to a dedicated CPU for true parallelism.
                 * Creation order i -> CPU (i % fm_affinity), so threads
                 * run genuinely concurrently on separate cores, making
                 * instruction-level windows (e.g. arena publication)
                 * observable. */
                cpu_set_t cs;
                CPU_ZERO(&cs);
                CPU_SET(fm_child_count % fm_affinity, &cs);
                pthread_setaffinity_np(*thread, sizeof(cs), &cs);
            }
        }
        pthread_mutex_unlock(&fm_id_lock);
    }
    return ret;
}

/* ---- pthread_mutex ---- */

int
pthread_mutex_lock(pthread_mutex_t *m) {
    fm_init();
    int ret = real_mutex_lock(m);
    fm_switch();
    return ret;
}

int
pthread_mutex_unlock(pthread_mutex_t *m) {
    fm_init();
    int ret = real_mutex_unlock(m);
    fm_switch();
    return ret;
}

int
pthread_mutex_trylock(pthread_mutex_t *m) {
    fm_init();
    int ret = real_mutex_trylock(m);
    fm_switch();
    return ret;
}

/* ---- pthread_cond ---- */

int
pthread_cond_wait(pthread_cond_t *c, pthread_mutex_t *m) {
    fm_init();
    int ret = real_cond_wait(c, m);
    fm_switch();
    return ret;
}

int
pthread_cond_timedwait(pthread_cond_t *c, pthread_mutex_t *m,
                       const struct timespec *abstime) {
    fm_init();
    int ret = real_cond_timedwait(c, m, abstime);
    fm_switch();
    return ret;
}

int
pthread_cond_signal(pthread_cond_t *c) {
    fm_init();
    int ret = real_cond_signal(c);
    fm_switch();
    return ret;
}

int
pthread_cond_broadcast(pthread_cond_t *c) {
    fm_init();
    int ret = real_cond_broadcast(c);
    fm_switch();
    return ret;
}

/* ---- pthread_rwlock ---- */

int
pthread_rwlock_rdlock(pthread_rwlock_t *l) {
    fm_init();
    int ret = real_rwlock_rdlock(l);
    fm_switch();
    return ret;
}

int
pthread_rwlock_wrlock(pthread_rwlock_t *l) {
    fm_init();
    int ret = real_rwlock_wrlock(l);
    fm_switch();
    return ret;
}

int
pthread_rwlock_unlock(pthread_rwlock_t *l) {
    fm_init();
    int ret = real_rwlock_unlock(l);
    fm_switch();
    return ret;
}

/* ---- pthread_barrier ---- */

int
pthread_barrier_wait(pthread_barrier_t *b) {
    fm_init();
    int ret = real_barrier_wait(b);
    fm_switch();
    return ret;
}
