package avui

import (
	"errors"
	"sync"
	"sync/atomic"
	"testing"
	"unicode/utf8"
)

func TestABIVersionAndCheck(t *testing.T) {
	major, minor := ABIVersion()
	if major != 1 || minor != 0 {
		t.Fatalf("ABIVersion = %d.%d, want 1.0", major, minor)
	}
	cMajor, cMinor := CompiledABIVersion()
	if cMajor != 1 || cMinor != 0 {
		t.Fatalf("CompiledABIVersion = %d.%d, want 1.0", cMajor, cMinor)
	}
	if err := CheckABI(); err != nil {
		t.Fatalf("CheckABI: %v", err)
	}
}

func TestRuntimeDefaultAppID(t *testing.T) {
	rt, err := NewRuntime(nil)
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	defer rt.Close()
	id, err := rt.AppID()
	if err != nil {
		t.Fatalf("AppID: %v", err)
	}
	if id != "avui.embedded" {
		t.Fatalf("AppID = %q, want %q", id, "avui.embedded")
	}
}

func TestRuntimeCustomAppIDWithEmbeddedNUL(t *testing.T) {
	const want = "swarm\x00B05-G1"
	rt, err := NewRuntime(&RuntimeOptions{AppID: want})
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	defer rt.Close()
	id, err := rt.AppID()
	if err != nil {
		t.Fatalf("AppID: %v", err)
	}
	if id != want {
		t.Fatalf("AppID = %q, want %q (embedded NUL must survive)", id, want)
	}
}

func TestRuntimeOptionsAndLogSink(t *testing.T) {
	var logs atomic.Int64
	rt, err := NewRuntime(&RuntimeOptions{
		AppID:               "avui.test.options",
		WorkerThreads:       2,
		WorkerQueueCapacity: 64,
		LogSink: func(level LogLevel, message string) {
			logs.Add(1)
		},
	})
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	if err := rt.RequestShutdown("test"); err != nil {
		t.Fatalf("RequestShutdown: %v", err)
	}
	rt.Close()
	rt.Close() // idempotent
	if _, err := rt.AppID(); !errors.Is(err, ErrClosed) {
		t.Fatalf("AppID after Close = %v, want ErrClosed", err)
	}
	_ = logs.Load() // delivery is runtime-dependent; registration must not crash
}

func TestEventUIThreadDelivery(t *testing.T) {
	rt, err := NewRuntime(nil)
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	defer rt.Close()
	app, err := rt.App()
	if err != nil {
		t.Fatalf("App: %v", err)
	}
	defer app.Close()

	var mu sync.Mutex
	var got []string
	sub, err := app.OnEvent("app.*", func(event string) {
		mu.Lock()
		got = append(got, event)
		mu.Unlock()
	})
	if err != nil {
		t.Fatalf("OnEvent: %v", err)
	}
	if sub.ID() == 0 {
		t.Fatal("subscription ID is 0")
	}

	// Embedded NUL in the event name must survive the boundary.
	if err := app.Emit("app.pi\x00ng"); err != nil {
		t.Fatalf("Emit: %v", err)
	}
	// UI-thread callbacks run only when the queue drains.
	mu.Lock()
	if len(got) != 0 {
		mu.Unlock()
		t.Fatalf("UI callback ran before Drain")
	}
	mu.Unlock()

	drained, err := rt.Drain(100)
	if err != nil {
		t.Fatalf("Drain: %v", err)
	}
	if drained != 1 {
		t.Fatalf("drained = %d, want 1", drained)
	}
	mu.Lock()
	defer mu.Unlock()
	if len(got) != 1 || got[0] != "app.pi\x00ng" {
		t.Fatalf("got = %q, want [\"app.pi\\x00ng\"]", got)
	}
}

func TestEventCallingThreadDelivery(t *testing.T) {
	rt, err := NewRuntime(nil)
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	defer rt.Close()
	app, err := rt.App()
	if err != nil {
		t.Fatalf("App: %v", err)
	}
	defer app.Close()

	var called atomic.Int64
	if _, err := app.OnEventThread(CallbackThreadCalling, "*", func(event string) {
		called.Add(1)
	}); err != nil {
		t.Fatalf("OnEventThread: %v", err)
	}
	if err := app.Emit("sync.event"); err != nil {
		t.Fatalf("Emit: %v", err)
	}
	// CALLING-thread subscribers run synchronously before Emit returns.
	if called.Load() != 1 {
		t.Fatalf("calling-thread callback count = %d, want 1", called.Load())
	}
}

func TestEventPatternFiltering(t *testing.T) {
	rt, err := NewRuntime(nil)
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	defer rt.Close()
	app, err := rt.App()
	if err != nil {
		t.Fatalf("App: %v", err)
	}
	defer app.Close()

	var appHits, allHits atomic.Int64
	if _, err := app.OnEventThread(CallbackThreadCalling, "app.*", func(string) { appHits.Add(1) }); err != nil {
		t.Fatalf("OnEvent app.*: %v", err)
	}
	if _, err := app.OnEventThread(CallbackThreadCalling, "*", func(string) { allHits.Add(1) }); err != nil {
		t.Fatalf("OnEvent *: %v", err)
	}
	if err := app.Emit("app.one"); err != nil {
		t.Fatalf("Emit app.one: %v", err)
	}
	if err := app.Emit("other.two"); err != nil {
		t.Fatalf("Emit other.two: %v", err)
	}
	if appHits.Load() != 1 || allHits.Load() != 2 {
		t.Fatalf("appHits=%d allHits=%d, want 1 and 2", appHits.Load(), allHits.Load())
	}
}

func TestOffEvent(t *testing.T) {
	rt, err := NewRuntime(nil)
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	defer rt.Close()
	app, err := rt.App()
	if err != nil {
		t.Fatalf("App: %v", err)
	}
	defer app.Close()

	var hits atomic.Int64
	sub, err := app.OnEventThread(CallbackThreadCalling, "*", func(string) { hits.Add(1) })
	if err != nil {
		t.Fatalf("OnEvent: %v", err)
	}
	if err := app.Emit("a"); err != nil {
		t.Fatalf("Emit: %v", err)
	}
	if err := sub.Off(); err != nil {
		t.Fatalf("Off: %v", err)
	}
	if err := app.Emit("b"); err != nil {
		t.Fatalf("Emit after Off: %v", err)
	}
	if hits.Load() != 1 {
		t.Fatalf("hits = %d, want 1 (no callback after Off)", hits.Load())
	}
	if err := sub.Off(); err != nil {
		t.Fatalf("second Off = %v, want nil", err)
	}
}

func TestInvalidUTF8Rejected(t *testing.T) {
	rt, err := NewRuntime(nil)
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	defer rt.Close()
	app, err := rt.App()
	if err != nil {
		t.Fatalf("App: %v", err)
	}
	defer app.Close()

	bad := string([]byte{'o', 'k', 0xff, 0xfe})
	if utf8.ValidString(bad) {
		t.Fatal("test string is unexpectedly valid UTF-8")
	}
	err = app.Emit(bad)
	var aerr *Error
	if !errors.As(err, &aerr) {
		t.Fatalf("Emit invalid UTF-8 = %v, want *Error", err)
	}
	if aerr.Status != StatusInvalidArgument {
		t.Fatalf("status = %v, want StatusInvalidArgument", aerr.Status)
	}
	if aerr.CodeString != "abi.invalid_utf8" {
		t.Fatalf("CodeString = %q, want abi.invalid_utf8", aerr.CodeString)
	}
	if aerr.Code == 0 {
		t.Fatal("Code is 0 on a filled error")
	}
	if aerr.Message == "" {
		t.Fatal("Message is empty on a filled error")
	}
}

func TestHeadlessSession(t *testing.T) {
	rt, err := NewRuntime(nil)
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	defer rt.Close()

	s, err := rt.AcquireTerminal(&TerminalOptions{
		InputModes:     InputModesDefault,
		Headless:       true,
		HeadlessWidth:  100,
		HeadlessHeight: 40,
	})
	if err != nil {
		t.Fatalf("AcquireTerminal: %v", err)
	}

	// A second acquisition on a busy runtime fails with the structured error.
	_, err = rt.AcquireTerminal(&TerminalOptions{Headless: true})
	var aerr *Error
	if !errors.As(err, &aerr) {
		t.Fatalf("duplicate acquire = %v, want *Error", err)
	}
	if aerr.CodeString != "terminal.already_acquired" {
		t.Fatalf("CodeString = %q, want terminal.already_acquired", aerr.CodeString)
	}
	if aerr.Category != CategoryRuntime {
		t.Fatalf("Category = %v, want CategoryRuntime", aerr.Category)
	}

	// Release restores the terminal and is idempotent; the E1 lifecycle ends
	// with the release, so the session is then simply closed.
	s.Release()
	s.Release() // idempotent
	if err := s.Close(); err != nil {
		t.Fatalf("s.Close: %v", err)
	}
	if err := s.Close(); err != nil {
		t.Fatalf("second s.Close = %v, want nil", err)
	}
}

func TestRuntimeCloseReleasesChildren(t *testing.T) {
	rt, err := NewRuntime(nil)
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	s, err := rt.AcquireTerminal(&TerminalOptions{Headless: true})
	if err != nil {
		t.Fatalf("AcquireTerminal: %v", err)
	}
	app, err := rt.App()
	if err != nil {
		t.Fatalf("App: %v", err)
	}
	if _, err := app.OnEvent("*", func(string) {}); err != nil {
		t.Fatalf("OnEvent: %v", err)
	}

	if err := rt.Close(); err != nil {
		t.Fatalf("Runtime.Close: %v", err)
	}
	// Children torn down by the parent: their own Close is a no-op, use is
	// ErrClosed, and nothing touches freed C handles.
	if err := app.Close(); err != nil {
		t.Fatalf("app.Close after runtime close: %v", err)
	}
	if err := s.Close(); err != nil {
		t.Fatalf("session.Close after runtime close: %v", err)
	}
	if err := app.Emit("x"); !errors.Is(err, ErrClosed) {
		t.Fatalf("Emit after teardown = %v, want ErrClosed", err)
	}
}

// TestDetachedHandleAtCLevel exercises the C ABI's detach path directly:
// destroying a runtime with a live app handle detaches it, and later calls
// on the app fail with the structured "abi.handle_detached" error. The Go
// wrappers never reach this path (Runtime.Close releases children first),
// so the test drives the low-level wrappers.
func TestDetachedHandleAtCLevel(t *testing.T) {
	rt, err := cRuntimeCreate(nil)
	if err != nil {
		t.Fatalf("cRuntimeCreate: %v", err)
	}
	app, err := cRuntimeApp(rt)
	if err != nil {
		t.Fatalf("cRuntimeApp: %v", err)
	}
	cRuntimeDestroy(rt)
	err = cAppEmitEvent(app, "x")
	var aerr *Error
	if !errors.As(err, &aerr) {
		t.Fatalf("Emit on detached app = %v, want *Error", err)
	}
	if aerr.CodeString != "abi.handle_detached" {
		t.Fatalf("CodeString = %q, want abi.handle_detached", aerr.CodeString)
	}
	cAppDestroy(app) // still safe on a detached handle
}

func TestCrossGoroutineEmitHandoff(t *testing.T) {
	rt, err := NewRuntime(nil)
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	defer rt.Close()
	app, err := rt.App()
	if err != nil {
		t.Fatalf("App: %v", err)
	}
	defer app.Close()

	var hits atomic.Int64
	if _, err := app.OnEvent("worker.*", func(string) { hits.Add(1) }); err != nil {
		t.Fatalf("OnEvent: %v", err)
	}

	// Thread-affinity handoff: a non-UI goroutine emits; the UI-thread
	// subscription is delivered by Drain on this goroutine.
	const emitters = 4
	const perEmitter = 25
	var wg sync.WaitGroup
	for i := 0; i < emitters; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for j := 0; j < perEmitter; j++ {
				if err := app.Emit("worker.tick"); err != nil {
					t.Errorf("Emit: %v", err)
					return
				}
			}
		}()
	}
	wg.Wait()

	var total uint32
	for {
		n, err := rt.Drain(100)
		if err != nil {
			t.Fatalf("Drain: %v", err)
		}
		total += n
		if n == 0 {
			break
		}
	}
	if total != emitters*perEmitter {
		t.Fatalf("drained = %d, want %d", total, emitters*perEmitter)
	}
	if hits.Load() != emitters*perEmitter {
		t.Fatalf("hits = %d, want %d", hits.Load(), emitters*perEmitter)
	}
}

func TestConcurrentDrainRejected(t *testing.T) {
	rt, err := NewRuntime(nil)
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	defer rt.Close()

	rt.drainMu.Lock() // simulate an in-flight drain
	defer rt.drainMu.Unlock()
	if _, err := rt.Drain(1); !errors.Is(err, ErrConcurrentDrain) {
		t.Fatalf("Drain concurrent = %v, want ErrConcurrentDrain", err)
	}
}

func TestUseAfterClose(t *testing.T) {
	rt, err := NewRuntime(nil)
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	app, err := rt.App()
	if err != nil {
		t.Fatalf("App: %v", err)
	}
	if err := app.Close(); err != nil {
		t.Fatalf("app.Close: %v", err)
	}
	if err := app.Emit("x"); !errors.Is(err, ErrClosed) {
		t.Fatalf("Emit after Close = %v, want ErrClosed", err)
	}
	if _, err := app.OnEvent("*", func(string) {}); !errors.Is(err, ErrClosed) {
		t.Fatalf("OnEvent after Close = %v, want ErrClosed", err)
	}
	rt.Close()
	if _, err := rt.Drain(1); !errors.Is(err, ErrClosed) {
		t.Fatalf("Drain after Close = %v, want ErrClosed", err)
	}
	if _, err := rt.App(); !errors.Is(err, ErrClosed) {
		t.Fatalf("App after Close = %v, want ErrClosed", err)
	}
}

// TestSizeVersionedStructs drives the ABI's size-gated struct contract
// directly: a caller compiled against an older, smaller struct (declared
// size covering only the `size` field) must get all defaults, and a
// declared size below the size field itself must be rejected with
// "abi.struct_size".
func TestSizeVersionedStructs(t *testing.T) {
	id, err := probeTruncatedRuntimeOptions()
	if err != nil {
		t.Fatalf("truncated options: %v", err)
	}
	if id != "avui.embedded" {
		t.Fatalf("app id = %q, want default %q", id, "avui.embedded")
	}

	err = probeBadStructSize()
	var aerr *Error
	if !errors.As(err, &aerr) {
		t.Fatalf("bad struct size = %v, want *Error", err)
	}
	if aerr.Status != StatusInvalidArgument {
		t.Fatalf("status = %v, want StatusInvalidArgument", aerr.Status)
	}
	if aerr.CodeString != "abi.struct_size" {
		t.Fatalf("CodeString = %q, want abi.struct_size", aerr.CodeString)
	}
}

func TestCallbackPanicContained(t *testing.T) {
	var panicked atomic.Int64
	SetCallbackPanicHandler(func(any) { panicked.Add(1) })
	defer SetCallbackPanicHandler(nil)

	rt, err := NewRuntime(nil)
	if err != nil {
		t.Fatalf("NewRuntime: %v", err)
	}
	defer rt.Close()
	app, err := rt.App()
	if err != nil {
		t.Fatalf("App: %v", err)
	}
	defer app.Close()

	if _, err := app.OnEventThread(CallbackThreadCalling, "*", func(string) {
		panic("boom")
	}); err != nil {
		t.Fatalf("OnEvent: %v", err)
	}
	// The panic is recovered at the trampoline; Emit still succeeds and the
	// process survives.
	if err := app.Emit("panic.event"); err != nil {
		t.Fatalf("Emit: %v", err)
	}
	if panicked.Load() != 1 {
		t.Fatalf("panic handler calls = %d, want 1", panicked.Load())
	}
	if CallbackPanicCount() == 0 {
		t.Fatal("CallbackPanicCount did not count the contained panic")
	}
}
