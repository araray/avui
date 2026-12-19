package avui

/*
// The staged shared libraries live in bindings/.native. This host's ld
// ignores -L paths containing "..", so the link goes through the local
// .native symlink (-> ../.native) to keep the -L string flat.
#cgo CFLAGS: -I${SRCDIR}/../../cpp/include
#cgo LDFLAGS: -L${SRCDIR}/.native -lavui_c -lavui_config -lavui_core -lstdc++ -lm -Wl,-rpath,${SRCDIR}/.native

#include <stdlib.h>
#include <avui/c/avui_c.h>

// Addresses of the Go export trampolines (definitions are emitted by
// //export in callbacks.go). The helpers keep function-pointer conversion
// entirely in C so no cgo function-pointer conversion is needed in Go.
extern void avuiGoEventTrampoline(void *user_data, const char *event_utf8,
                                  size_t event_len);
extern void avuiGoLogTrampoline(void *user_data, int32_t level,
                                const char *message, size_t message_len);

static avui_event_fn avui_go_event_fn(void) { return &avuiGoEventTrampoline; }
static avui_log_fn avui_go_log_fn(void) { return &avuiGoLogTrampoline; }

// Carry a runtime/cgo.Handle through void* user_data without a Go-side
// uintptr->unsafe.Pointer conversion (go vet unsafeptr).
static void* avui_go_user_data(uintptr_t h) { return (void*)h; }
*/
import "C"

import (
	"runtime/cgo"
	"unsafe"
)

// Aliases so the non-cgo files can name the opaque C handle types.
type cRuntime = C.avui_runtime_h
type cApp = C.avui_app_h
type cSession = C.avui_session_h

// ABI version of the headers this package compiles against.
const cCompiledABIMajor = uint32(C.AVUI_C_ABI_MAJOR)
const cCompiledABIMinor = uint32(C.AVUI_C_ABI_MINOR)

// maxCIntLen clamps a C size_t length to what C.GoBytes accepts. ABI
// messages are bounded far below this; the clamp is defensive only.
const maxCIntLen = C.size_t(1<<31 - 1)

// cString copies s into C memory for the duration of one call. The ABI's
// empty string is NULL + 0, so an empty Go string returns (nil, 0) and no
// allocation. Embedded NUL bytes are preserved by the explicit length.
// Free a non-nil result with C.free after the call returns (inputs are
// borrowed for the call only).
func cString(s string) (*C.char, C.size_t) {
	if len(s) == 0 {
		return nil, 0
	}
	return (*C.char)(C.CBytes([]byte(s))), C.size_t(len(s))
}

// goStringN copies a borrowed length-bearing C buffer into a Go string,
// preserving embedded NUL bytes.
func goStringN(p *C.char, n C.size_t) string {
	if p == nil || n == 0 {
		return ""
	}
	if n > maxCIntLen {
		n = maxCIntLen
	}
	return string(C.GoBytes(unsafe.Pointer(p), C.int(n)))
}

func newCError() C.avui_error_t {
	var e C.avui_error_t
	e.size = C.uint32_t(C.sizeof_avui_error_t)
	return e
}

// extractError converts a non-OK status plus its filled projection into a
// Go *Error, copying every string before any further C call can invalidate
// the callee-owned buffers. The cause chain is read from the calling
// thread's last-error store, which the accessor entry points never disturb.
func extractError(status C.avui_status, cerr *C.avui_error_t) error {
	if status == C.AVUI_STATUS_OK {
		return nil
	}
	e := &Error{Status: Status(status)}
	if cerr != nil {
		e.Code = int32(cerr.code)
		e.Category = Category(cerr.category)
		e.Retryable = cerr.retryable != 0
		e.Fatal = cerr.fatal != 0
		e.Message = goStringN(cerr.message, cerr.message_len)
		e.ContextJSON = goStringN(cerr.context_json, cerr.context_json_len)
		e.CodeString = goStringN(cerr.code_string, cerr.code_string_len)
	}
	if n := uint32(C.avui_error_cause_count(nil)); n > 0 {
		e.Causes = make([]Cause, 0, n)
		for i := uint32(0); i < n; i++ {
			var c C.avui_error_cause_t
			c.size = C.uint32_t(C.sizeof_avui_error_cause_t)
			if C.avui_error_cause(nil, C.uint32_t(i), &c) != C.AVUI_STATUS_OK {
				break
			}
			e.Causes = append(e.Causes, Cause{
				Type:    goStringN(c._type, c.type_len),
				Message: goStringN(c.message, c.message_len),
			})
		}
	}
	return e
}

func cABIVersion() uint32 { return uint32(C.avui_abi_version()) }

// cHandlePtr packs a cgo.Handle into the void* user_data slot of a C call.
func cHandlePtr(h cgo.Handle) unsafe.Pointer {
	return C.avui_go_user_data(C.uintptr_t(h))
}

// cRuntimeOptions mirrors avui_runtime_options_t with plain Go values. The
// ABI treats absent/zero fields as defaults; an empty AppID selects the
// documented default app id.
type cRuntimeOptions struct {
	appID                    string
	workerThreads            uint32
	workerQueueCapacity      uint32
	maxBackendEventsPerCycle uint32
	maxIdleWaitMS            int64
	logUserData              unsafe.Pointer // runtime/cgo.Handle, or nil
}

func cRuntimeCreate(o *cRuntimeOptions) (cRuntime, error) {
	cerr := newCError()
	var copts C.avui_runtime_options_t
	var popts *C.avui_runtime_options_t
	if o != nil {
		copts.size = C.uint32_t(C.sizeof_avui_runtime_options_t)
		if len(o.appID) > 0 {
			ptr, n := cString(o.appID)
			defer C.free(unsafe.Pointer(ptr))
			copts.app_id = ptr
			copts.app_id_len = n
		}
		copts.worker_threads = C.uint32_t(o.workerThreads)
		copts.worker_queue_capacity = C.uint32_t(o.workerQueueCapacity)
		copts.max_backend_events_per_cycle = C.uint32_t(o.maxBackendEventsPerCycle)
		copts.max_idle_wait_ms = C.int64_t(o.maxIdleWaitMS)
		if o.logUserData != nil {
			copts.log_sink = C.avui_go_log_fn()
			copts.log_user_data = o.logUserData
		}
		popts = &copts
	}
	var h C.avui_runtime_h
	st := C.avui_runtime_create(popts, &h, &cerr)
	if st != C.AVUI_STATUS_OK {
		return nil, extractError(st, &cerr)
	}
	return h, nil
}

func cRuntimeDestroy(h cRuntime) { C.avui_runtime_destroy(h) }

func cRuntimeAppIDCopy(h cRuntime) (string, error) {
	cerr := newCError()
	var ptr *C.char
	var n C.size_t
	st := C.avui_runtime_app_id_copy(h, &ptr, &n, &cerr)
	if st != C.AVUI_STATUS_OK {
		return "", extractError(st, &cerr)
	}
	defer C.avui_free(unsafe.Pointer(ptr))
	return goStringN(ptr, n), nil
}

func cRuntimeRequestShutdown(h cRuntime, reason string) error {
	cerr := newCError()
	ptr, n := cString(reason)
	if ptr != nil {
		defer C.free(unsafe.Pointer(ptr))
	}
	st := C.avui_runtime_request_shutdown(h, ptr, n, &cerr)
	return extractError(st, &cerr)
}

func cRuntimeDrain(h cRuntime, maxMessages uint32) (uint32, error) {
	cerr := newCError()
	var drained C.uint32_t
	st := C.avui_runtime_drain(h, C.uint32_t(maxMessages), &drained, &cerr)
	if st != C.AVUI_STATUS_OK {
		return 0, extractError(st, &cerr)
	}
	return uint32(drained), nil
}

func cRuntimeApp(rt cRuntime) (cApp, error) {
	cerr := newCError()
	var h C.avui_app_h
	st := C.avui_runtime_app(rt, &h, &cerr)
	if st != C.AVUI_STATUS_OK {
		return nil, extractError(st, &cerr)
	}
	return h, nil
}

func cAppDestroy(h cApp) { C.avui_app_destroy(h) }

// cOnEvent subscribes via avui_on_event_ex. userData is a runtime/cgo.Handle
// carried as void*; it must stay valid until a matching cOffEvent (or
// cAppDestroy) has returned.
func cOnEvent(app cApp, pattern string, thread int32, userData unsafe.Pointer) (uint64, error) {
	cerr := newCError()
	var sub C.avui_event_subscription_t
	sub.size = C.uint32_t(C.sizeof_avui_event_subscription_t)
	ptr, n := cString(pattern)
	if ptr != nil {
		defer C.free(unsafe.Pointer(ptr))
	}
	sub.pattern = ptr
	sub.pattern_len = n
	sub.fn = C.avui_go_event_fn()
	sub.user_data = userData
	sub.thread = C.int32_t(thread)
	var id C.uint64_t
	st := C.avui_on_event_ex(app, &sub, &id, &cerr)
	if st != C.AVUI_STATUS_OK {
		return 0, extractError(st, &cerr)
	}
	return uint64(id), nil
}

// cOffEvent unregisters every subscription matching (trampoline, userData).
// After it returns, no matching callback is in flight or will run again, so
// the caller may delete the cgo.Handle.
func cOffEvent(app cApp, userData unsafe.Pointer) error {
	cerr := newCError()
	st := C.avui_off_event(app, C.avui_go_event_fn(), userData, &cerr)
	return extractError(st, &cerr)
}

func cAppEmitEvent(app cApp, event string) error {
	cerr := newCError()
	ptr, n := cString(event)
	if ptr != nil {
		defer C.free(unsafe.Pointer(ptr))
	}
	st := C.avui_app_emit_event(app, ptr, n, &cerr)
	return extractError(st, &cerr)
}

type cTerminalOptions struct {
	inputModeFlags           uint32
	maxBackendEventsPerCycle uint32
	maxIdleWaitMS            int64
	headless                 bool
	headlessWidth            uint32
	headlessHeight           uint32
}

func cTerminalAcquire(rt cRuntime, o *cTerminalOptions) (cSession, error) {
	cerr := newCError()
	var copts C.avui_terminal_options_t
	var popts *C.avui_terminal_options_t
	if o != nil {
		copts.size = C.uint32_t(C.sizeof_avui_terminal_options_t)
		copts.input_mode_flags = C.uint32_t(o.inputModeFlags)
		copts.max_backend_events_per_cycle = C.uint32_t(o.maxBackendEventsPerCycle)
		copts.max_idle_wait_ms = C.int64_t(o.maxIdleWaitMS)
		if o.headless {
			copts.use_headless_backend = 1
			copts.headless_width = C.uint32_t(o.headlessWidth)
			copts.headless_height = C.uint32_t(o.headlessHeight)
		}
		popts = &copts
	}
	var h C.avui_session_h
	st := C.avui_terminal_acquire(rt, popts, &h, &cerr)
	if st != C.AVUI_STATUS_OK {
		return nil, extractError(st, &cerr)
	}
	return h, nil
}

// cSessionResize host-resizes through the session's backend. The Go binding
// always wants the effective size, so the out pointers are never NULL.
func cSessionResize(h cSession, cols, rows uint32) (uint32, uint32, error) {
	cerr := newCError()
	var outCols, outRows C.uint32_t
	st := C.avui_session_resize(h, C.uint32_t(cols), C.uint32_t(rows),
		&outCols, &outRows, &cerr)
	if st != C.AVUI_STATUS_OK {
		return 0, 0, extractError(st, &cerr)
	}
	return uint32(outCols), uint32(outRows), nil
}

func cSessionRelease(h cSession) { C.avui_session_release(h) }

func cSessionDestroy(h cSession) { C.avui_session_destroy(h) }
