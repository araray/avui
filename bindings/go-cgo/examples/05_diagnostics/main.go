// avui_c embedding example 05 of 05: diagnostics (AVUI-ABI-001…009).
//
// Attaches a host log sink at runtime creation and reports the record
// count the runtime actually emits (this example opens no terminal
// session, and the runtime logs only terminal acquisition, so the
// observed count is zero), requests a lane-0 shutdown with a reason,
// then exercises PARENT-FIRST destruction: the runtime is destroyed
// while the untracked app handle is still live, and every later use of
// that handle fails with the structured abi.handle_detached error.
//
// Run from bindings/go-cgo:
//
//	go run ./examples/05_diagnostics
package main

import (
	"errors"
	"fmt"
	"os"
	"sync/atomic"

	avui "avui/bindings/go-cgo"
)

var failures int

func check(cond bool, what string) {
	if !cond {
		failures++
		fmt.Fprintf(os.Stderr, "FAIL 05_diagnostics: %s\n", what)
	}
}

func bail() {
	fmt.Fprintf(os.Stderr, "%d diagnostics check(s) failed\n", failures)
	os.Exit(1)
}

func main() {
	fmt.Println("avui diagnostics")

	// The sink may be invoked from runtime-internal threads, so the record
	// counter is atomic; it must never print or block.
	var records atomic.Int64
	rt, err := avui.NewRuntime(&avui.RuntimeOptions{
		AppID: "avui-examples/diagnostics",
		LogSink: func(level avui.LogLevel, message string) {
			records.Add(1)
		},
	})
	check(err == nil, "runtime create with log sink")
	check(rt != nil, "runtime handle")
	if rt == nil {
		bail()
	}
	check(records.Load() == 0, "a quiescent runtime emits no log records")
	fmt.Printf("log ok sink-attached records=%d\n", records.Load())

	check(rt.RequestShutdown("demo.complete") == nil, "shutdown request")
	fmt.Println("shutdown ok reason=demo.complete")

	// Parent-first destruction: the untracked handle stays live across it.
	app, err := rt.AppUntracked()
	check(err == nil, "untracked app handle")
	check(app != nil, "app handle non-nil")
	if app == nil {
		bail()
	}
	check(rt.Close() == nil, "parent-first runtime close")

	emitErr := app.Emit("demo.orphan")
	var aerr *avui.Error
	check(errors.As(emitErr, &aerr),
		"emit on the detached handle must fail structured")
	if aerr != nil {
		check(aerr.Status == avui.StatusError, "detach status")
		check(aerr.Category == avui.CategoryRuntime, "detach category")
		check(aerr.CodeString == "abi.handle_detached", "detach code")
		check(len(aerr.Causes) == 0, "detach carries no causes")
		fmt.Println("runtime ok destroyed parent-first")
		fmt.Printf("app ok detached error=%s\n", aerr.CodeString)
	} else {
		fmt.Println("runtime ok destroyed parent-first")
	}

	// avui_app_destroy on the detached handle: clean exactly-once.
	check(app.Close() == nil, "app destroy on the detached handle")

	if failures != 0 {
		bail()
	}
	fmt.Println("diagnostics ok")
}
