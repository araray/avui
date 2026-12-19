// avui_c embedding example 03 of 05: headless terminal
// (AVUI-ABI-006; terminal-session lifecycle of AVUI-ABI-002/003).
//
// Acquires the deterministic in-memory headless backend at an explicit
// size with an explicit input-mode bit set, proves the busy-runtime
// double-acquisition failure (structured "terminal.already_acquired"),
// then exercises release idempotency and the exactly-once session
// destruction, ending child-before-parent.
//
// Run from bindings/go-cgo:
//
//	go run ./examples/03_headless_terminal
package main

import (
	"errors"
	"fmt"
	"os"
	"runtime"

	avui "avui/bindings/go-cgo"
)

var failures int

func check(cond bool, what string) {
	if !cond {
		failures++
		fmt.Fprintf(os.Stderr, "FAIL 03_headless_terminal: %s\n", what)
	}
}

func bail() {
	fmt.Fprintf(os.Stderr, "%d headless-terminal check(s) failed\n", failures)
	os.Exit(1)
}

func main() {
	// The UI thread must stay put: terminal acquisition binds the calling
	// OS thread as the single writer.
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()

	fmt.Println("avui headless terminal")

	rt, err := avui.NewRuntime(&avui.RuntimeOptions{
		AppID: "avui-examples/headless-terminal",
	})
	check(err == nil, "runtime create")
	check(rt != nil, "runtime handle")
	if rt == nil {
		bail()
	}

	const wantFlags = avui.InputModeBracketedPaste |
		avui.InputModeFocusEvents |
		avui.InputModeMouseSGR1006
	opts := &avui.TerminalOptions{
		InputModes:     wantFlags, // BRACKETED_PASTE|FOCUS|MOUSE_SGR1006; KITTY exists but is not requested
		Headless:       true,
		HeadlessWidth:  120,
		HeadlessHeight: 30,
	}
	check(uint32(opts.InputModes) == 7, "requested input-mode bits must be 7")

	s, err := rt.AcquireTerminal(opts)
	check(err == nil, "headless terminal acquire")
	check(s != nil, "session handle")
	if s == nil {
		bail()
	}
	fmt.Printf("session ok acquired %dx%d headless\n",
		opts.HeadlessWidth, opts.HeadlessHeight)
	fmt.Printf("flags ok requested=%d\n", uint32(opts.InputModes))

	// A second acquisition on the busy runtime fails structured.
	second, err := rt.AcquireTerminal(opts)
	check(second == nil, "double acquire must not yield a handle")
	var aerr *avui.Error
	check(errors.As(err, &aerr), "double acquire must fail structured")
	if aerr != nil {
		check(aerr.Status == avui.StatusError, "already-acquired status")
		check(aerr.Category == avui.CategoryRuntime, "already-acquired category")
		check(aerr.CodeString == "terminal.already_acquired", "already-acquired code")
		check(aerr.Retryable, "duplicate acquisition is retryable")
		check(!aerr.Fatal, "duplicate acquisition is not fatal")
	}
	fmt.Println("double-acquire ok error=terminal.already_acquired")

	// Release is idempotent; the handle stays valid for Close. That the
	// session still closes cleanly after two releases is the proof the
	// handle survived both.
	check(s != nil, "session handle live at release")
	s.Release()
	fmt.Println("release ok")
	s.Release()
	fmt.Println("release ok idempotent")

	check(s.Close() == nil, "session destroy")
	fmt.Println("destroy ok session")

	check(rt.Close() == nil, "runtime close")

	if failures != 0 {
		bail()
	}
	fmt.Println("headless terminal ok")
}
