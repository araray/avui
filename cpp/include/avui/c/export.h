/* Export and calling-convention contract for the avui_c facade
 * (AVUI-ABI-002, AVUI-CPP-007; spec file 11 §12.3.1).
 *
 * AVUI_C_API marks every exported function of the stable C ABI. The shared
 * library is built with hidden default visibility, so only AVUI_C_API
 * declarations (and nothing C++) appear in the dynamic symbol table.
 *
 * AVUI_C_CALL fixes the calling convention. It is empty on every supported
 * 64-bit target; on 32-bit Windows it pins __cdecl so C++ name decoration
 * choices can never leak into the ABI.
 *
 * Define AVUI_C_STATIC when linking the facade statically (no dllimport),
 * and AVUI_C_BUILDING_LIBRARY when compiling the facade itself.
 */
#ifndef AVUI_C_EXPORT_H
#define AVUI_C_EXPORT_H

#if defined(AVUI_C_STATIC)
#define AVUI_C_API
#elif defined(_WIN32) || defined(__CYGWIN__)
#if defined(AVUI_C_BUILDING_LIBRARY)
#define AVUI_C_API __declspec(dllexport)
#else
#define AVUI_C_API __declspec(dllimport)
#endif
#elif defined(__GNUC__) || defined(__clang__)
#define AVUI_C_API __attribute__((visibility("default")))
#else
#define AVUI_C_API
#endif

#if defined(_WIN32) && !defined(_WIN64)
#define AVUI_C_CALL __cdecl
#else
#define AVUI_C_CALL
#endif

#endif /* AVUI_C_EXPORT_H */
