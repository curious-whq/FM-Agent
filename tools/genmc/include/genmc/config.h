#ifndef GENMC_CONFIG_H
#define GENMC_CONFIG_H

/* Bug report contact information. */
#define PACKAGE_BUGREPORT "michalis.kokologiannakis@inf.ethz.ch"

/* Compile-time feature flags (also available as compile definitions via genmc_config_includes). */
#define BUILD_LLI
#ifndef ENABLE_GENMC_DEBUG
/* #undef ENABLE_GENMC_DEBUG */
#endif
#define EMIT_NA_LABELS 1

#endif /* GENMC_CONFIG_H */
