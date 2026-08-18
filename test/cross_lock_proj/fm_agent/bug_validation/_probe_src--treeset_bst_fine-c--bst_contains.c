#include <stdio.h>
#include <stdlib.h>
#include <limits.h>
#include "../../src/treeset_bst_fine.h"

int main(void) {
    bst_t t;
    bst_init(&t);

    int actual, expected, passed;

    actual   = bst_contains(&t, INT_MIN);
    /* Per spec: the head sentinel (key=INT_MIN) is a node examined during traversal,
       so bst_contains(t, INT_MIN) should return true. */
    expected = 1;
    passed   = (actual != expected);

    if (passed) {
        printf("CONFIRMED — actual: %d | expected: %d\n", actual, expected);
    } else {
        printf("NOT CONFIRMED — actual matched expected: %d\n", actual);
    }

    bst_destroy(&t);
    return 0;
}
