// [SPEC]
// Unit: src/datastore-c/store_ab.c
//
// store_ab(int a, int b) -> void
//
// Pre-condition:
//   - Neither lock_a nor lock_b is held by the calling thread.
//   - Both mutexes are in a valid (initialized, non-destroyed) state.
//
// Post-condition:
//   - value_a == a and value_b == b.
//   - Both lock_a and lock_b are released (neither is held by the calling thread).
//   - From the perspective of any observer that acquires both lock_a and lock_b
//     before reading, the update of value_a and value_b is atomic — both fields
//     reflect this call's arguments, or neither does.
//
// Concurrency-contract:
//   Thread-safety: lock-guarded (the function internally acquires lock_a and lock_b
//     to serialize access to the shared values)
//   Memory-ordering: pthread_mutex_lock provides acquire semantics;
//     pthread_mutex_unlock provides release semantics; all writes to value_a and
//     value_b within the critical section are visible to any thread that subsequently
//     acquires both locks
//   Atomicity: both value_a and value_b are updated as an indivisible pair with
//     respect to any other thread that acquires both locks before accessing either
//     shared variable
//   Shared-state: value_a (written), value_b (written), lock_a (acquired and released),
//     lock_b (acquired and released)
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
