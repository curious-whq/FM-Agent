typedef void *(*fm_thread_fn)(void *);

extern int __VERIFIER_thread_create(
    const void *attr, fm_thread_fn start, void *arg);
extern void *__VERIFIER_thread_join(unsigned long thread);
extern void __VERIFIER_assert_fail(
    const char *expr, const char *file, int line);

extern void counter_reset(void);
extern void counter_increment(void);
extern int counter_read(void);

static void *worker(void *arg) {
    (void)arg;
    counter_increment();
    return (void *)0;
}

int main(void) {
    unsigned long t0;
    unsigned long t1;

    counter_reset();

    t0 = (unsigned long)__VERIFIER_thread_create(
        (void *)0, worker, (void *)0);
    t1 = (unsigned long)__VERIFIER_thread_create(
        (void *)0, worker, (void *)0);

    __VERIFIER_thread_join(t0);
    __VERIFIER_thread_join(t1);

    if (counter_read() != 2) {
        __VERIFIER_assert_fail("counter_read() == 2", __FILE__, __LINE__);
    }

    return 0;
}
