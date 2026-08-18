/* Stub for glibc __assert_fail: delegate to GenMC's verifier assert so that
 * assert() in linked bitcode becomes a real safety check. */
extern void __VERIFIER_assert_fail(const char *, const char *, int);

void
__assert_fail(const char *expr, const char *file, int line, const char *fn) {
    (void)fn;
    __VERIFIER_assert_fail(expr, file, line);
    __builtin_trap();
}
