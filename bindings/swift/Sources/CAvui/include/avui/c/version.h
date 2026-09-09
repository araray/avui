/* ABI version contract for the avui_c facade (AVUI-ABI-009; spec file 11
 * §12.3.1).
 *
 * The ABI is versioned as a packed major/minor integer, major << 16 | minor.
 * Within a major, every change is additive: new functions, new struct fields
 * appended after the declared `size` gate, and new error codes. A breaking
 * change ships as a new ABI major with a parallel symbol surface: the major
 * N library exports this same surface under the ELF symbol-version node
 * AVUI_ABI_<N> (the version script is owned by the packaging task), so two
 * majors coexist in one process and each avui_abi_version() reports its own
 * packed version. On platforms without symbol versioning, coexistence is by
 * soname major plus RTLD_LOCAL/dlmopen loading.
 */
#ifndef AVUI_C_VERSION_H
#define AVUI_C_VERSION_H

#include <stdint.h>

#include <avui/c/export.h>

#ifdef __cplusplus
extern "C" {
#endif

#define AVUI_C_ABI_MAJOR 1u
#define AVUI_C_ABI_MINOR 0u
#define AVUI_C_ABI_VERSION \
    ((uint32_t)((AVUI_C_ABI_MAJOR << 16) | AVUI_C_ABI_MINOR))

/* ELF symbol-version node carrying this major's symbol surface. */
#define AVUI_C_SYMBOL_VERSION_NODE "AVUI_ABI_1"

/* Packed ABI version of the loaded library: major << 16 | minor. Never
 * fails; callable before any other entry point. */
AVUI_C_API uint32_t AVUI_C_CALL avui_abi_version(void);

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* AVUI_C_VERSION_H */
