#include "jemalloc/internal/jemalloc_preamble.h"
#include "jemalloc/internal/atomic.h"
#include <pthread.h>
#include <stdbool.h>
void flag_init(void);
void flag_publish(void);
bool flag_observe(void);
