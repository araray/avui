// Package avui is the Go cgo binding over the canonical AVUI C ABI
// (cpp/include/avui/c/*.h, manifest cpp/abi/avui_c_abi.json; AVUI-ABI-012).
// It consumes only the stable C surface — opaque handles, pointer+length
// UTF-8 strings, size-versioned structs, and the Schema 12.1 structured
// error object — never any C++ internals.
//
// # Building the C library
//
// The package links the static archives libavui_cabi.a (the facade compiled
// from cpp/src/c plus the E1 runtime sources) and libavui_{terminal,config,
// core}.a from a native build. Run scripts/build-cabi.sh from this directory
// to stage them into .lib/ (the default link location, gitignored):
//
//	AVUI_CORE_LIBDIR=/path/to/build/cpp ./scripts/build-cabi.sh
//
// To link against a different staged install, override with CGO_CFLAGS /
// CGO_LDFLAGS (appended after the package defaults).
//
// # Ownership
//
// Every handle (Runtime, App, Session) owns a C handle and must be closed
// exactly once with Close. Close is idempotent and safe to call repeatedly.
// A finalizer backstop releases leaked handles at GC time and counts them
// (see FinalizerCloseCount), but finalizers are never the cleanup contract:
// they run at an arbitrary later time, on an arbitrary thread, and may never
// run at all. Always Close explicitly — defer r.Close() at construction.
//
// Destruction is child-before-parent, but Runtime.Close releases any live
// sessions and app handles it still tracks, so closing a parent first is
// safe; the children's own Close calls then become no-ops.
//
// # Threads
//
// The UI thread is the goroutine that acquires the terminal and drains the
// queue; it must call runtime.LockOSThread before Runtime.AcquireTerminal
// and keep calling Session.Release / Runtime.Drain from that same locked
// thread (the C ABI binds the calling thread as the single terminal writer).
// Runtime.Emit (via App), Runtime.RequestShutdown, and App.Emit are the
// thread-affinity handoff: they are safe to call from any goroutine and
// never make the caller a terminal writer. UI-thread subscriptions deliver
// when Drain runs on the UI thread; CallbackThreadCalling subscriptions run
// synchronously on the emitter's goroutine before Emit returns.
//
// Callback reentrancy rule (cgo constraint): never call Subscription.Off,
// App.Close, or Runtime.Close from inside an event or log callback. The C
// side drains in-flight invocations during unregister/destroy, and a Go
// callback that blocks in unregister deadlocks that drain. Unregister before
// or after the callback runs, not from within it.
//
// # Strings
//
// Go strings are length-bearing and may contain embedded NUL bytes; the ABI
// preserves them. Invalid UTF-8 is rejected with StatusInvalidArgument and
// the structured "abi.invalid_utf8" error — never truncated or sanitized.
//
// # Errors
//
// Every fallible call returns nil or *Error carrying the full Schema 12.1
// projection (dotted CodeString, Category, Retryable/Fatal classification,
// optional ContextJSON, and the cause chain). ErrClosed reports Go-side
// use-after-close; ErrConcurrentDrain reports a Drain racing another Drain.
package avui
