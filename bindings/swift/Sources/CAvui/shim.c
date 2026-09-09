/* Compile-time anchor for the CAvui target: keeps the module buildable and
 * proves the vendored canonical headers are self-contained under the
 * package's own include root. All declarations live in the headers; this
 * translation unit defines nothing. */
#include "include/avui/c/avui_c.h"
