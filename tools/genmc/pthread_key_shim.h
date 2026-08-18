/* Compile-time shim for GenMC's limited pthread runtime.
 *
 * GenMC's runtime pthread.h typedefs __VERIFIER_* types but omits
 * pthread_key_t. Under GenMC compilation glibc's pthreadtypes.h is skipped
 * (-D_BITS_PTHREADTYPES_*), so pthread type names come from the runtime —
 * except pthread_key_t, which this shim provides. sigevent_t/sigthread.h
 * also reference pthread_attr_t/pthread_t; those exist in the runtime, so
 * no action is needed for them.
 */
#ifndef FM_AGENT_PTHREAD_KEY_SHIM_H
#define FM_AGENT_PTHREAD_KEY_SHIM_H

#include <stddef.h>

#ifndef __VERIFIER_key_t
typedef unsigned long pthread_key_t;

/* Declarations only: harness scenarios never call these (tsd is modeled
 * with harness-owned storage). Bodies would be wrong; leaving them as
 * declared-only means any accidental call is a compile error. */
int pthread_key_create(pthread_key_t *key, void (*destructor)(void *));
int pthread_setspecific(pthread_key_t key, const void *value);
void *pthread_getspecific(pthread_key_t key);
int pthread_key_delete(pthread_key_t key);
#endif

#endif
