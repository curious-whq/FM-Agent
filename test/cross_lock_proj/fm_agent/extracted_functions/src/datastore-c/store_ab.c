// [SPEC]
// Unit: src/datastore-c/store_ab.c
//
// store_ab(int a, int b) -> void
//
// Pre-condition:
//   - lock_a and lock_b are statically initialized, non-recursive pthread mutexes.
//   - Neither lock_a nor lock_b is held by the calling thread on entry.
//   - a and b are any int values in the valid range.
//
// Post-condition:
//   - lock_a and lock_b are both unlocked; no lock is left held on any return path.
//   - value_a equals the input parameter a and value_b equals the input parameter b.
//   - The assignments to value_a and value_b are serialized with respect to any
//     concurrent store operation on the same globals: no thread can observe one
//     global updated without the other while reading with both locks held.
//   - If store_ab and store_ba are called concurrently from different threads,
//     both calls return (no indefinite blocking); the final values of value_a
//     and value_b reflect the last writer to complete.
//
// Concurrency-contract:
//   Thread-safety: lock-guarded — mutual exclusion is provided internally via
//     pthread_mutex_lock on lock_a and lock_b before the shared writes.
//   Memory-ordering: pthread_mutex_lock provides acquire semantics and
//     pthread_mutex_unlock provides release semantics. The unlock in thread T1
//     synchronizes-with a subsequent lock on the same mutex in thread T2,
//     guaranteeing that T2 sees T1's writes to value_a and value_b.
//   Atomicity: value_a and value_b are updated as an atomic pair — under
//     two-phase locking, both globals are written before either lock is released,
//     so a concurrent observer holding at least one of the same locks sees either
//     neither write or both writes.
//   Shared-state: lock_a (mutex, acquired and released by store_ab and store_ba),
//     lock_b (mutex, acquired and released by store_ab and store_ba),
//     value_a (written by store_ab and store_ba, not read),
//     value_b (written by store_ab and store_ba, not read).
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

void store_ab(int a, int b) {
    pthread_mutex_lock(&lock_a);
    pthread_mutex_lock(&lock_b);
    value_a = a;
    value_b = b;
    pthread_mutex_unlock(&lock_b);
    pthread_mutex_unlock(&lock_a);
}
