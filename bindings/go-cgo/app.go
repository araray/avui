package avui

import (
	"runtime"
	"runtime/cgo"
	"sync"
)

// CallbackThread is the declared invoking thread of a subscription
// (avui_callback_thread).
type CallbackThread int32

const (
	// CallbackThreadUI runs the callback on the runtime/UI thread: the
	// thread running the run loop, or the thread inside Runtime.Drain.
	CallbackThreadUI CallbackThread = iota
	// CallbackThreadCalling runs the callback synchronously on the goroutine
	// calling App.Emit, before Emit returns.
	CallbackThreadCalling
)

// App owns an avui_app_h: a subscription registry over the runtime's
// canonical application. Close never destroys the application itself.
type App struct {
	mu   sync.RWMutex
	h    cApp
	rt   *Runtime
	subs map[*Subscription]struct{}
}

func finalizeApp(a *App) {
	if a.closeImpl() {
		finalizerCloses.Add(1)
	}
}

// Close unregisters every subscription and drains any in-flight invocation
// before returning: no callback runs after Close returns. Idempotent; a
// no-op after Runtime.Close. Never call Close from inside an event
// callback (see the package documentation).
func (a *App) Close() error {
	a.closeImpl()
	return nil
}

// closeImpl reports whether it destroyed a live handle.
func (a *App) closeImpl() bool {
	a.mu.Lock()
	if a.h == nil {
		a.mu.Unlock()
		return false
	}
	subs := make([]*Subscription, 0, len(a.subs))
	for s := range a.subs {
		subs = append(subs, s)
	}
	a.subs = make(map[*Subscription]struct{})
	h := a.h
	a.h = nil
	a.mu.Unlock()

	// The C destroy unregisters everything and waits out in-flight foreign
	// invocations; only then may the cgo handles be deleted.
	cAppDestroy(h)
	for _, s := range subs {
		s.releaseHandle()
	}
	runtime.SetFinalizer(a, nil)
	a.rt.deregisterApp(a)
	return true
}

// destroyC is Runtime.Close's child teardown; it takes only a.mu.
func (a *App) destroyC() {
	a.mu.Lock()
	if a.h == nil {
		a.mu.Unlock()
		return
	}
	subs := make([]*Subscription, 0, len(a.subs))
	for s := range a.subs {
		subs = append(subs, s)
	}
	a.subs = make(map[*Subscription]struct{})
	h := a.h
	a.h = nil
	a.mu.Unlock()

	cAppDestroy(h)
	for _, s := range subs {
		s.releaseHandle()
	}
	runtime.SetFinalizer(a, nil)
}

// OnEvent subscribes fn to events matching pattern on the UI thread.
// pattern is an exact event name, a prefix pattern ending in ".*", or "*"
// for all events. The event name passed to fn is length-bearing: embedded
// NUL bytes are preserved. fn must not call Off, App.Close, or
// Runtime.Close (see the package documentation).
func (a *App) OnEvent(pattern string, fn func(event string)) (*Subscription, error) {
	return a.OnEventThread(CallbackThreadUI, pattern, fn)
}

// OnEventThread subscribes with an explicit invoking-thread declaration.
func (a *App) OnEventThread(thread CallbackThread, pattern string, fn func(event string)) (*Subscription, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.h == nil {
		return nil, ErrClosed
	}
	h := cgo.NewHandle(fn)
	id, err := cOnEvent(a.h, pattern, int32(thread), cHandlePtr(h))
	if err != nil {
		h.Delete()
		return nil, err
	}
	s := &Subscription{app: a, h: h, id: id}
	a.subs[s] = struct{}{}
	return s, nil
}

// Emit posts a host-originated event. It is safe to call from any
// goroutine: CallbackThreadCalling subscribers run synchronously before
// Emit returns; CallbackThreadUI subscribers are queued and run when the
// runtime queue drains on the UI thread.
func (a *App) Emit(event string) error {
	a.mu.RLock()
	defer a.mu.RUnlock()
	if a.h == nil {
		return ErrClosed
	}
	return cAppEmitEvent(a.h, event)
}

// Subscription is one registered event callback. Off is the explicit
// unregister; if the owning App is Closed first, Off becomes a no-op.
type Subscription struct {
	app *App
	h   cgo.Handle
	id  uint64

	once   sync.Once
	offErr error
}

// ID is the ABI subscription id assigned at registration.
func (s *Subscription) ID() uint64 { return s.id }

// Off unregisters the subscription. After Off returns, the callback is not
// in flight and will never run again; the cgo handle is then deleted.
// Idempotent. Never call Off from inside the callback itself.
func (s *Subscription) Off() error {
	s.once.Do(func() {
		// Holding RLock across the C call keeps the app handle alive;
		// App.Close waits for this RLock, and the C drain inside
		// avui_off_event waits only for foreign in-flight callbacks, which
		// never take a.mu.
		s.app.mu.RLock()
		h := s.app.h
		if h != nil {
			s.offErr = cOffEvent(h, cHandlePtr(s.h))
		}
		s.app.mu.RUnlock()
		s.h.Delete()
		s.app.mu.Lock()
		delete(s.app.subs, s)
		s.app.mu.Unlock()
	})
	return s.offErr
}

// releaseHandle is App teardown's handle cleanup. The C-side unregister and
// drain already happened in avui_app_destroy, so only the cgo handle
// remains; the shared once keeps this from racing a concurrent Off.
func (s *Subscription) releaseHandle() {
	s.once.Do(func() {
		s.h.Delete()
	})
}
