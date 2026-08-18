#define _GNU_SOURCE
#include <stdlib.h>
#include <stdio.h>
#include <signal.h>
#include <setjmp.h>

static int g_malloc_fail = 0;
static sigjmp_buf g_abort_jmp;

void *__real_malloc(size_t size);

void *__wrap_malloc(size_t size) {
    if (g_malloc_fail) {
        g_malloc_fail = 0;
        return NULL;
    }
    return __real_malloc(size);
}

static void on_sigabrt(int sig) {
    (void)sig;
    siglongjmp(g_abort_jmp, 1);
}

#include "treeset_bst_fine.h"

int main(void) {
    struct sigaction sa;
    sa.sa_handler = on_sigabrt;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = 0;
    sigaction(SIGABRT, &sa, NULL);

    bst_t tree;
    bst_init(&tree);

    g_malloc_fail = 1;

    if (sigsetjmp(g_abort_jmp, 1) == 0) {
        bool result = bst_add(&tree, 42);
        printf("NOT CONFIRMED — bst_add returned: %d (expected abort)\n", result);
        bst_destroy(&tree);
    } else {
        printf("CONFIRMED — abort() called via assert(n) on malloc failure instead of returning NULL\n");
    }
    return 0;
}
