// avui_c embedding example 04 of 05: memory, string, and error
// contracts (AVUI-ABI-004/006/007/008).
//
// The high-level wrappers cover the string contracts — the embedded-NUL
// application-id round trip and the structured rejection of invalid
// UTF-8 — so parts (b) and (c) use them. (The copy's extra trailing NUL
// terminator is a C-buffer property the wrapper's Go-string copy cannot
// observe; the Rust sibling omits that check equally.) The allocator
// pairing (a) and the owned error-copy lifecycle (d) have no wrapper
// equivalent — the high-level avui.Error is already an owned projection
// with no clear operation — so they drive the raw C surface through a
// local cgo preamble, like the Rust example drives avui::sys.
//
// Run from bindings/go-cgo:
//
//	go run ./examples/04_contracts
package main

/*
#cgo CFLAGS: -I${SRCDIR}/../../../../cpp/include
#cgo LDFLAGS: -L${SRCDIR}/.native -lavui_c -lavui_config -lavui_core -lstdc++ -lm -Wl,-rpath,${SRCDIR}/.native

#include <stdlib.h>
#include <avui/c/avui_c.h>
*/
import "C"

import (
	"errors"
	"fmt"
	"os"
	"unicode/utf8"
	"unsafe"

	avui "avui/bindings/go-cgo"
)

var failures int

func check(cond bool, what string) {
	if !cond {
		failures++
		fmt.Fprintf(os.Stderr, "FAIL 04_contracts: %s\n", what)
	}
}

func bail() {
	fmt.Fprintf(os.Stderr, "%d contracts check(s) failed\n", failures)
	os.Exit(1)
}

// fnv1a32 is the facade's stable code mapping: FNV-1a of the dotted code
// text (0 reserved for "no error"; a hash of 0 remaps to -1).
func fnv1a32(s string) int32 {
	var hash uint32 = 0x811C9DC5
	for i := 0; i < len(s); i++ {
		hash ^= uint32(s[i])
		hash *= 0x01000193
	}
	if hash == 0 {
		return -1
	}
	return int32(hash)
}

// goBytes copies a borrowed length-bearing C buffer into a Go byte
// slice before any further C call can invalidate it.
func goBytes(p *C.char, n C.size_t) []byte {
	if p == nil || n == 0 {
		return nil
	}
	if n > 1<<31-1 {
		n = 1<<31 - 1
	}
	return C.GoBytes(unsafe.Pointer(p), C.int(n))
}

func main() {
	fmt.Println("avui contracts")

	// (a) allocator pairing: a 64-byte block writes and reads back,
	// avui_alloc(0) returns NULL, and avui_free(NULL) is safe.
	block := C.avui_alloc(64)
	check(block != nil, "avui_alloc(64) must return a block")
	if block == nil {
		bail()
	}
	for i := 0; i < 64; i++ {
		*(*byte)(unsafe.Add(block, uintptr(i))) = byte(i*37 + 11)
	}
	bytesOK := true
	for i := 0; i < 64; i++ {
		if *(*byte)(unsafe.Add(block, uintptr(i))) != byte(i*37+11) {
			bytesOK = false
		}
	}
	check(bytesOK, "64-byte block must round-trip the written pattern")
	C.avui_free(block)
	check(C.avui_alloc(0) == nil, "avui_alloc(0) returns NULL")
	C.avui_free(nil) // documented NULL-safe
	fmt.Println("alloc ok pairing 64")

	// (b) an embedded NUL in the application id survives the round trip.
	embedded := "avui-examples\x00contracts-probe"
	check(len(embedded) == 29, "embedded app id must be 29 bytes")
	rt, err := avui.NewRuntime(&avui.RuntimeOptions{AppID: embedded})
	check(err == nil, "runtime create with embedded NUL")
	check(rt != nil, "runtime handle")
	if rt == nil {
		bail()
	}
	id, err := rt.AppID()
	check(err == nil, "app id copy")
	check(len(id) == 29, "round-trip length must stay 29")
	check(id == embedded, "embedded NUL must survive the round trip")
	fmt.Printf("utf8 ok embedded-nul roundtrip len=%d\n", len(id))
	check(rt.Close() == nil, "runtime close")

	// (c) invalid UTF-8 is rejected with the structured abi.invalid_utf8.
	invalid := "avui-examples\xffcontracts-probe"
	check(!utf8.ValidString(invalid), "probe string must be invalid UTF-8")
	rt2, err := avui.NewRuntime(&avui.RuntimeOptions{AppID: invalid})
	check(err != nil, "runtime creation with invalid UTF-8 must fail")
	check(rt2 == nil, "failed create must not yield a runtime")
	var aerr *avui.Error
	check(errors.As(err, &aerr), "rejection must be the structured error")
	if aerr != nil {
		check(aerr.Status == avui.StatusInvalidArgument, "invalid-utf8 status")
		check(aerr.Category == avui.CategoryRuntime, "invalid-utf8 category")
		check(aerr.CodeString == "abi.invalid_utf8", "invalid-utf8 code")
		check(!aerr.Retryable, "boundary rejection is not retryable")
		check(!aerr.Fatal, "boundary rejection is not fatal")
		check(len(aerr.Causes) == 0, "boundary rejection carries no causes")
		check(aerr.Code == fnv1a32("abi.invalid_utf8"), "stable string-mapped code")
	}
	fmt.Println("utf8 ok invalid rejected error=abi.invalid_utf8")

	// (d) raw-FFI error lifecycle: fill a borrowed projection with the
	// same failure, deep-copy it, compare, then release the owned copy.
	// No fallible avui_c call may intervene between the create and the
	// copy: the borrowed projection aliases the thread's last-error store.
	var borrowed C.avui_error_t
	borrowed.size = C.uint32_t(C.sizeof_avui_error_t)
	var rawOpts C.avui_runtime_options_t
	rawOpts.size = C.uint32_t(C.sizeof_avui_runtime_options_t)
	invalidBuf := C.CBytes([]byte(invalid))
	defer C.free(unsafe.Pointer(invalidBuf))
	rawOpts.app_id = (*C.char)(invalidBuf)
	rawOpts.app_id_len = C.size_t(len(invalid))
	var out C.avui_runtime_h
	st := C.avui_runtime_create(&rawOpts, &out, &borrowed)
	check(st == C.AVUI_STATUS_INVALID_ARGUMENT, "raw create with invalid UTF-8")
	check(out == nil, "failed create must not yield a handle")

	var owned C.avui_error_t
	owned.size = C.uint32_t(C.sizeof_avui_error_t)
	check(C.avui_error_copy(&borrowed, &owned) == C.AVUI_STATUS_OK,
		"error copy")
	check(owned.internal_store != nil, "copy must attach an owned store")
	check(owned.code == borrowed.code, "copy round-trips the code")
	check(owned.category == borrowed.category, "copy round-trips the category")
	check(owned.retryable == borrowed.retryable, "copy round-trips retryable")
	check(owned.fatal == borrowed.fatal, "copy round-trips fatal")
	check(string(goBytes(owned.code_string, owned.code_string_len)) ==
		string(goBytes(borrowed.code_string, borrowed.code_string_len)),
		"copy round-trips the code text")
	check(string(goBytes(owned.code_string, owned.code_string_len)) ==
		"abi.invalid_utf8", "owned code text")
	check(string(goBytes(owned.message, owned.message_len)) ==
		string(goBytes(borrowed.message, borrowed.message_len)),
		"copy round-trips the message")
	check(C.avui_error_cause_count(&owned) == C.avui_error_cause_count(&borrowed),
		"copy round-trips the cause chain")
	fmt.Println("error ok copy roundtrip")

	C.avui_error_free_contents(&owned)
	check(owned.code == 0, "freed projection reads as no error")
	check(owned.message == nil && owned.message_len == 0, "freed message reset")
	check(owned.code_string == nil && owned.code_string_len == 0,
		"freed code text reset")
	check(owned.internal_store == nil, "freed store detached")
	check(C.avui_error_cause_count(&owned) == 0, "freed chain is empty")
	C.avui_error_clear(&borrowed)
	check(borrowed.code == 0, "cleared projection reads as no error")
	fmt.Println("error ok cleared")

	if failures != 0 {
		bail()
	}
	fmt.Println("contracts ok")
}
