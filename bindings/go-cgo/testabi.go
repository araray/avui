package avui

/*
#include <avui/c/avui_c.h>
*/
import "C"

import "unsafe"

// Test-only probes of the ABI's size-gated struct contract. They exist
// because _test.go files cannot import "C"; they are not part of the
// public surface.

// probeTruncatedRuntimeOptions creates a runtime as a caller compiled
// against a minimal older struct would: the declared size covers only the
// `size` field, so every option must take its documented default. Returns
// the resulting app id.
func probeTruncatedRuntimeOptions() (string, error) {
	var opts C.avui_runtime_options_t
	opts.size = 4 // only the size field: everything else defaults
	cerr := newCError()
	var rt C.avui_runtime_h
	st := C.avui_runtime_create(&opts, &rt, &cerr)
	if st != C.AVUI_STATUS_OK {
		return "", extractError(st, &cerr)
	}
	defer C.avui_runtime_destroy(rt)
	var idPtr *C.char
	var idLen C.size_t
	st = C.avui_runtime_app_id_copy(rt, &idPtr, &idLen, &cerr)
	if st != C.AVUI_STATUS_OK {
		return "", extractError(st, &cerr)
	}
	defer C.avui_free(unsafe.Pointer(idPtr))
	return goStringN(idPtr, idLen), nil
}

// probeBadStructSize declares a size smaller than the size field itself;
// the ABI must reject it with the structured "abi.struct_size" error.
func probeBadStructSize() error {
	var opts C.avui_runtime_options_t
	opts.size = 0
	cerr := newCError()
	var rt C.avui_runtime_h
	st := C.avui_runtime_create(&opts, &rt, &cerr)
	return extractError(st, &cerr)
}
