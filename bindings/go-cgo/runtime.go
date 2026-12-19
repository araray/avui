package avui

import (
	"runtime"
	"runtime/cgo"
	"sync"
	"sync/atomic"
	"time"
)

// LogLevel mirrors the avui::observability::LogLevel ordinals carried by
// the C log sink callback (0=debug … 3=error).
type LogLevel int32

const (
	LogDebug LogLevel = iota
	LogInfo
	LogWarning
	LogError
)

// RuntimeOptions mirrors avui_runtime_options_t. The zero value selects the
// documented inert defaults: default app id "avui.embedded", bounded default
// worker pool and queue, no log sink. Runtime creation is side-effect-free
// (no terminal, threads, signals, stdio, network, or filesystem access).
type RuntimeOptions struct {
	// AppID is the application identity; empty selects the ABI default.
	// Embedded NUL bytes are preserved.
	AppID string
	// WorkerThreads sizes the worker pool; 0 selects the bounded default.
	WorkerThreads uint32
	// WorkerQueueCapacity bounds the worker queue; 0 selects the default.
	WorkerQueueCapacity uint32
	// MaxBackendEventsPerCycle bounds backend events per cycle; 0 is the
	// default.
	MaxBackendEventsPerCycle uint32
	// MaxIdleWait bounds idle waiting; <= 0 selects the runtime default.
	MaxIdleWait time.Duration
	// LogSink receives runtime diagnostics from runtime-internal threads
	// (never concurrently for one runtime) and must not block on UI state.
	// nil drops diagnostics.
	LogSink func(level LogLevel, message string)
}

// Runtime owns an avui_runtime_h. Close it exactly once (idempotently);
// the finalizer is a backstop only, never the cleanup contract.
type Runtime struct {
	mu       sync.RWMutex
	h        cRuntime
	logH     *cgo.Handle
	apps     map[*App]struct{}
	sessions map[*Session]struct{}
	drainMu  sync.Mutex
}

var finalizerCloses atomic.Int64

// FinalizerCloseCount reports how many leaked handles the GC backstop has
// closed. It stays 0 when every handle is Closed explicitly.
func FinalizerCloseCount() int64 { return finalizerCloses.Load() }

func finalizeRuntime(r *Runtime) {
	if r.closeImpl() {
		finalizerCloses.Add(1)
	}
}

// NewRuntime creates a runtime. opts may be nil for all defaults.
func NewRuntime(opts *RuntimeOptions) (*Runtime, error) {
	var co *cRuntimeOptions
	var logH *cgo.Handle
	if opts != nil {
		co = &cRuntimeOptions{
			appID:                    opts.AppID,
			workerThreads:            opts.WorkerThreads,
			workerQueueCapacity:      opts.WorkerQueueCapacity,
			maxBackendEventsPerCycle: opts.MaxBackendEventsPerCycle,
			maxIdleWaitMS:            -1,
		}
		if opts.MaxIdleWait > 0 {
			co.maxIdleWaitMS = opts.MaxIdleWait.Milliseconds()
		}
		if opts.LogSink != nil {
			h := cgo.NewHandle(opts.LogSink)
			logH = &h
			co.logUserData = cHandlePtr(h)
		}
	}
	h, err := cRuntimeCreate(co)
	if err != nil {
		if logH != nil {
			logH.Delete()
		}
		return nil, err
	}
	r := &Runtime{
		h:        h,
		logH:     logH,
		apps:     make(map[*App]struct{}),
		sessions: make(map[*Session]struct{}),
	}
	runtime.SetFinalizer(r, finalizeRuntime)
	return r, nil
}

// Close releases the runtime. It first releases any live sessions and app
// handles it still tracks (child-before-parent), then destroys the C
// runtime; the children's own Close calls afterwards are no-ops. Close is
// idempotent and returns nil on repeat calls.
func (r *Runtime) Close() error {
	r.closeImpl()
	return nil
}

// closeImpl reports whether it destroyed a live handle.
func (r *Runtime) closeImpl() bool {
	r.mu.Lock()
	if r.h == nil {
		r.mu.Unlock()
		return false
	}
	sessions := make([]*Session, 0, len(r.sessions))
	for s := range r.sessions {
		sessions = append(sessions, s)
	}
	apps := make([]*App, 0, len(r.apps))
	for a := range r.apps {
		apps = append(apps, a)
	}
	r.sessions = make(map[*Session]struct{})
	r.apps = make(map[*App]struct{})
	h := r.h
	r.h = nil
	logH := r.logH
	r.logH = nil
	r.mu.Unlock()

	// Child-before-parent. The child teardown takes only the child's own
	// lock, and child methods never take r.mu while holding theirs, so this
	// cannot deadlock with concurrent child use.
	for _, s := range sessions {
		s.destroyC()
	}
	for _, a := range apps {
		a.destroyC()
	}
	cRuntimeDestroy(h)
	// No log callback can run after destroy returns; the handle is dead.
	if logH != nil {
		logH.Delete()
	}
	runtime.SetFinalizer(r, nil)
	return true
}

// AppID returns the runtime's application id. Embedded NUL bytes are
// preserved.
func (r *Runtime) AppID() (string, error) {
	r.mu.RLock()
	defer r.mu.RUnlock()
	if r.h == nil {
		return "", ErrClosed
	}
	return cRuntimeAppIDCopy(r.h)
}

// RequestShutdown is the thread-safe handoff for asking the runtime to shut
// down; it enters queue lane 0 and never makes the calling goroutine a
// terminal writer.
func (r *Runtime) RequestShutdown(reason string) error {
	r.mu.RLock()
	defer r.mu.RUnlock()
	if r.h == nil {
		return ErrClosed
	}
	return cRuntimeRequestShutdown(r.h, reason)
}

// Drain drives up to maxMessages queued messages on the calling goroutine,
// which stands in as the UI thread for CallbackThreadUI subscriptions. Call
// it from the locked UI thread; it must not run concurrently with another
// Drain (ErrConcurrentDrain) or a run loop.
func (r *Runtime) Drain(maxMessages uint32) (uint32, error) {
	if !r.drainMu.TryLock() {
		return 0, ErrConcurrentDrain
	}
	defer r.drainMu.Unlock()
	r.mu.RLock()
	defer r.mu.RUnlock()
	if r.h == nil {
		return 0, ErrClosed
	}
	return cRuntimeDrain(r.h, maxMessages)
}

// App borrows the runtime's canonical application as an owned app handle.
// The handle owns its subscription registry only; Close it before (or via)
// Runtime.Close.
func (r *Runtime) App() (*App, error) {
	return r.app(false)
}

// AppUntracked borrows the canonical application as an owned app handle the
// runtime does not track. Runtime.Close destroys tracked app handles
// first (child-before-parent); an untracked handle instead stays live
// across it and is detached by avui_runtime_destroy, so every later call
// on it fails with the structured "abi.handle_detached" error while its own
// Close (avui_app_destroy) remains safe. Close it explicitly.
func (r *Runtime) AppUntracked() (*App, error) {
	return r.app(true)
}

func (r *Runtime) app(untracked bool) (*App, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.h == nil {
		return nil, ErrClosed
	}
	h, err := cRuntimeApp(r.h)
	if err != nil {
		return nil, err
	}
	a := &App{h: h, rt: r, subs: make(map[*Subscription]struct{})}
	if !untracked {
		r.apps[a] = struct{}{}
	}
	runtime.SetFinalizer(a, finalizeApp)
	return a, nil
}

// deregister removes a child from the parent maps. It is called without any
// child lock held, so the lock order is always rt.mu above child locks.
func (r *Runtime) deregisterApp(a *App) {
	r.mu.Lock()
	delete(r.apps, a)
	r.mu.Unlock()
}

func (r *Runtime) deregisterSession(s *Session) {
	r.mu.Lock()
	delete(r.sessions, s)
	r.mu.Unlock()
}
