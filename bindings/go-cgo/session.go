package avui

import (
	"runtime"
	"sync"
	"time"
)

// InputModeFlags are the AVUI_INPUT_MODE_* bits negotiated at terminal
// acquisition.
type InputModeFlags uint32

const (
	InputModeBracketedPaste InputModeFlags = 1 << iota
	InputModeFocusEvents
	InputModeMouseSGR1006
	InputModeKittyKeyboard
)

// InputModesDefault is the E1 default set requested when the C field is
// absent: all four modes (unsupported modes drop out at discovery).
const InputModesDefault = InputModeBracketedPaste | InputModeFocusEvents |
	InputModeMouseSGR1006 | InputModeKittyKeyboard

// TerminalOptions mirrors avui_terminal_options_t. Because Go always
// declares the full struct size, a zero InputModes means "no optional input
// modes" — pass InputModesDefault for the E1 default negotiation.
type TerminalOptions struct {
	InputModes               InputModeFlags
	MaxBackendEventsPerCycle uint32        // 0 inherits the runtime bound
	MaxIdleWait              time.Duration // <= 0 inherits the runtime bound
	// Headless selects the deterministic in-memory headless backend
	// (golden tests and embedding without a TTY).
	Headless       bool
	HeadlessWidth  uint32 // 0 -> 80
	HeadlessHeight uint32 // 0 -> 24
}

// Session owns an avui_session_h: one terminal acquisition. The goroutine
// that acquires it must be locked to its OS thread (runtime.LockOSThread)
// and must run Release and Runtime.Drain from that thread; the C ABI binds
// the acquiring thread as the single terminal writer.
type Session struct {
	mu sync.RWMutex
	h  cSession
	rt *Runtime
}

func finalizeSession(s *Session) {
	if s.closeImpl() {
		finalizerCloses.Add(1)
	}
}

// AcquireTerminal acquires the terminal through the runtime's backend (or
// the headless backend when requested) and binds the calling thread as the
// UI writer. A second acquisition on a busy runtime fails with the
// structured "terminal.already_acquired" error. After a Release (and
// before Close), acquisition succeeds again and starts a fresh application
// lifecycle; the released lifecycle stays terminated.
func (r *Runtime) AcquireTerminal(opts *TerminalOptions) (*Session, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.h == nil {
		return nil, ErrClosed
	}
	var co *cTerminalOptions
	if opts != nil {
		co = &cTerminalOptions{
			inputModeFlags:           uint32(opts.InputModes),
			maxBackendEventsPerCycle: opts.MaxBackendEventsPerCycle,
			maxIdleWaitMS:            -1,
			headless:                 opts.Headless,
			headlessWidth:            opts.HeadlessWidth,
			headlessHeight:           opts.HeadlessHeight,
		}
		if opts.MaxIdleWait > 0 {
			co.maxIdleWaitMS = opts.MaxIdleWait.Milliseconds()
		}
	}
	h, err := cTerminalAcquire(r.h, co)
	if err != nil {
		return nil, err
	}
	s := &Session{h: h, rt: r}
	r.sessions[s] = struct{}{}
	runtime.SetFinalizer(s, finalizeSession)
	return s, nil
}

// Release releases the terminal, restoring the prior terminal state before
// returning. Idempotent: the handle stays valid for Close. Call it from the
// UI thread.
func (s *Session) Release() {
	s.mu.RLock()
	defer s.mu.RUnlock()
	if s.h == nil {
		return
	}
	cSessionRelease(s.h)
}

// Resize host-resizes the live terminal through the session's backend and
// returns the effective post-resize cell dimensions; the runtime settles
// the matching view.resized notification before returning. Zero columns or
// rows fail with StatusInvalidArgument; a released (but not destroyed)
// session fails with the structured "terminal.not_acquired" error. Call it
// from the UI thread.
func (s *Session) Resize(cols, rows uint32) (uint32, uint32, error) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	if s.h == nil {
		return 0, 0, ErrClosed
	}
	return cSessionResize(s.h, cols, rows)
}

// Close releases (if needed) and destroys the session handle. Idempotent; a
// no-op after Runtime.Close.
func (s *Session) Close() error {
	s.closeImpl()
	return nil
}

// closeImpl reports whether it destroyed a live handle.
func (s *Session) closeImpl() bool {
	s.mu.Lock()
	if s.h == nil {
		s.mu.Unlock()
		return false
	}
	h := s.h
	s.h = nil
	s.mu.Unlock()

	cSessionDestroy(h) // release (if needed) + destroy
	runtime.SetFinalizer(s, nil)
	s.rt.deregisterSession(s)
	return true
}

// destroyC is Runtime.Close's child teardown; it takes only s.mu.
func (s *Session) destroyC() {
	s.mu.Lock()
	if s.h == nil {
		s.mu.Unlock()
		return
	}
	h := s.h
	s.h = nil
	s.mu.Unlock()

	cSessionDestroy(h)
	runtime.SetFinalizer(s, nil)
}
