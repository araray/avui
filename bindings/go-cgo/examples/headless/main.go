// Headless embedding example over the AVUI C ABI: create a runtime, acquire
// the deterministic in-memory headless terminal, subscribe to events, emit
// one from another goroutine (the thread-affinity handoff), drain the queue
// on the UI thread, and tear everything down explicitly.
//
// Run from bindings/go-cgo (the package links the staged shared libraries in
// bindings/.native through the local .native symlink):
//
//	go run ./examples/headless
package main

import (
	"fmt"
	"os"
	"runtime"

	avui "avui/bindings/go-cgo"
)

func main() {
	// The UI thread must stay put: terminal acquisition binds the calling
	// OS thread as the single writer.
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()

	major, minor := avui.ABIVersion()
	fmt.Printf("avui C ABI: %d.%d\n", major, minor)
	if err := avui.CheckABI(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}

	rt, err := avui.NewRuntime(&avui.RuntimeOptions{
		AppID: "avui.example.headless",
		LogSink: func(level avui.LogLevel, message string) {
			fmt.Printf("[log %d] %s\n", level, message)
		},
	})
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	defer rt.Close()

	id, err := rt.AppID()
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Println("app id:", id)

	// Headless terminal: no TTY required.
	session, err := rt.AcquireTerminal(&avui.TerminalOptions{
		InputModes:     avui.InputModesDefault,
		Headless:       true,
		HeadlessWidth:  72,
		HeadlessHeight: 24,
	})
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	defer session.Close()

	app, err := rt.App()
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	defer app.Close()

	sub, err := app.OnEvent("app.*", func(event string) {
		fmt.Println("ui thread received:", event)
	})
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	defer sub.Off()

	// Thread-affinity handoff: any goroutine may emit; the UI-thread
	// subscription runs when this thread drains the queue.
	done := make(chan error, 1)
	go func() {
		done <- app.Emit("app.started")
	}()
	if err := <-done; err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}

	drained, err := rt.Drain(100)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Println("drained messages:", drained)

	if err := rt.RequestShutdown("example done"); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Println("shutdown requested; clean teardown via deferred Close")
}
