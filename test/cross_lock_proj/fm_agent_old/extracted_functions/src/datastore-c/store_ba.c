// [SPEC]
// Unit: src/datastore-c/store_ba.c
//
// store_ba(int b, int a) -> void
//
// Pre-condition:
//   - Neither lock_a nor lock_b is held by the calling thread.
//   - Both mutexes are in a valid (initialized, non-destroyed) state.
//
// Post-condition:
//   - value_b == b and value_a == a.
//   - Both lock_b and lock_a are released (neither is held by the calling thread).
//   - From the perspective of any observer that acquires both lock_b and lock_a
//     before reading, the update of value_b and value_a is atomic — both fields
//     reflect this call's arguments, or neither does.
//
// Concurrency-contract:
//   Thread-safety: lock-guarded (the function internally acquires lock_b and lock_a
//     to serialize access to the shared values)
//   Memory-ordering: pthread_mutex_lock provides acquire semantics;
//     pthread_mutex_unlock provides release semantics; all writes to value_b and
//     value_a within the critical section are visible to any thread that subsequently
//     acquires both locks
//   Atomicity: both value_b and value_a are updated as an indivisible pair with
//     respect to any other thread that acquires both locks before accessing either
//     shared variable
//   Shared-state: value_b (written), value_a (written), lock_b (acquired and released),
//     lock_a (acquired and released)
// [SPEC]

// [INFO]
// (no callees)
// [INFO]

void store_ba(int b, int a) {
    pthread_mutex_lock(&lock_b);
    pthread_mutex_lock(&lock_a);
    value_b = b;
    value_a = a;
    pthread_mutex_unlock(&lock_a);
    pthread_mutex_unlock(&lock_b);
}
