// Package avui is the Go cgo binding over the canonical AVUI C ABI
// (cpp/include/avui/c/*.h, manifest cpp/abi/avui_c_abi.json; AVUI-ABI-012).
// It consumes only the stable C surface — opaque handles, pointer+length
// UTF-8 strings, size-versioned structs, and the Schema 12.1 structured
// error object — never any C++ internals.
//
// # Linking the C library
//
// The package links the staged shared libraries libavui_c.so,
// libavui_config.so, and libavui_core.so from bindings/.native (staged by
// bindings/scripts/stage-native.sh; the libraries resolve their own siblings
// via $ORIGIN rpath). This host's ld ignores -L paths containing "..", so
// the link goes through the local .native symlink (-> ../.native), which
// must exist next to go.mod. The link line also embeds an absolute rpath to
// the same directory, so built binaries run without LD_LIBRARY_PATH.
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
// safe; the children's own Close calls then become no-ops. AppUntracked
// opts out of that tracking to expose the ABI's own parent-first contract:
// the untracked handle stays live across Runtime.Close (the C side detaches
// it), later calls fail with the structured "abi.handle_detached" error, and
// its own Close remains safe.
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
