// avui_c embedding example 02 of 05: event bus (AVUI-ABI-005).
//
// One app handle carries three subscriptions: an exact event name and a
// ".*" prefix pattern on the UI thread (App.OnEvent), and the "*"
// wildcard on the CALLING thread (App.OnEventThread with an explicit
// thread declaration). Emits run CALLING subscribers synchronously before
// returning; UI subscribers run when Runtime.Drain drains the posted
// delivery on the calling goroutine standing in as the UI thread.
// Subscription.Off unregisters exactly the one (callback, user_data) pair,
// and nothing fires for it afterwards.
//
// Run from bindings/go-cgo:
//
//	go run ./examples/02_event_bus
package main

import (
	"fmt"
	"os"
	"sync/atomic"

	avui "avui/bindings/go-cgo"
)

const (
	patExact  = "app.lifecycle.started"
	patPrefix = "app.worker.*"
	evStart   = "app.lifecycle.started"
	evWork    = "app.worker.progress"
)

var failures int

func check(cond bool, what string) {
	if !cond {
		failures++
		fmt.Fprintf(os.Stderr, "FAIL 02_event_bus: %s\n", what)
	}
}

func bail() {
	fmt.Fprintf(os.Stderr, "%d event-bus check(s) failed\n", failures)
	os.Exit(1)
}

// busCounts holds the per-subscription callback accounting. Every callback
// here runs on the main goroutine (CALLING at Emit, UI at Drain); the
// atomics keep the counters safe under the Go memory model regardless, and
// let the callbacks record mismatches without panicking (a panic inside a
// trampoline would be contained, not reported).
type busCounts struct {
	exact, prefix, wildcard atomic.Int32
	ui, calling             atomic.Int32
	badEvent                atomic.Int32
	unregistered            atomic.Bool
	afterOff                atomic.Bool
}

func main() {
	fmt.Println("avui event bus")

	c := &busCounts{}
	rt, err := avui.NewRuntime(&avui.RuntimeOptions{AppID: "avui-examples/event-bus"})
	check(err == nil, "runtime create")
	check(rt != nil, "runtime handle")
	if rt == nil {
		bail()
	}
	app, err := rt.App()
	check(err == nil, "app handle")
	check(app != nil, "app handle non-nil")
	if app == nil {
		bail()
	}

	subExact, err := app.OnEvent(patExact, func(event string) {
		if event != evStart {
			c.badEvent.Add(1)
		}
		c.exact.Add(1)
		c.ui.Add(1)
		if c.unregistered.Load() {
			c.afterOff.Store(true)
		}
	})
	check(err == nil, "subscribe exact")
	fmt.Printf("subscribe ok exact=%s\n", patExact)

	_, err = app.OnEvent(patPrefix, func(event string) {
		if event != evWork {
			c.badEvent.Add(1)
		}
		c.prefix.Add(1)
		c.ui.Add(1)
	})
	check(err == nil, "subscribe prefix")
	fmt.Printf("subscribe ok prefix=%s\n", patPrefix)

	subWild, err := app.OnEventThread(avui.CallbackThreadCalling, "*", func(string) {
		c.wildcard.Add(1)
		c.calling.Add(1)
	})
	check(err == nil, "subscribe wildcard")
	check(subWild.ID() != 0, "subscription id assigned")
	fmt.Println("subscribe ok wildcard=*")

	// Emit 1: the wildcard runs synchronously before Emit returns; the
	// exact subscription is queued for the drain.
	check(app.Emit(evStart) == nil, "emit 1")
	check(c.wildcard.Load() == 1, "wildcard runs at emit 1")
	fmt.Printf("emit ok %s\n", evStart)
	drained, err := rt.Drain(64)
	check(err == nil, "drain 1")
	check(drained >= 1, "emit must queue a UI delivery")
	check(c.exact.Load() == 1, "exact runs at drain 1")
	check(c.prefix.Load() == 0, "prefix must not match emit 1")
	fmt.Println("drain ok")

	// Emit 2: the prefix pattern matches; the exact name does not.
	check(app.Emit(evWork) == nil, "emit 2")
	check(c.wildcard.Load() == 2, "wildcard runs at emit 2")
	fmt.Printf("emit ok %s\n", evWork)
	drained, err = rt.Drain(64)
	check(err == nil, "drain 2")
	check(drained >= 1, "emit must queue a UI delivery")
	check(c.prefix.Load() == 1, "prefix runs at drain 2")
	check(c.exact.Load() == 1, "exact unchanged")
	fmt.Println("drain ok")

	// Unregister the exact subscription's (callback, user_data) pair.
	check(subExact.Off() == nil, "off exact")
	c.unregistered.Store(true)
	fmt.Println("off ok exact-unregistered")

	// Emit 3: the same event as emit 1, but the exact pair is gone — no
	// callback fires for it, before or at the drain.
	check(app.Emit(evStart) == nil, "emit 3")
	check(c.wildcard.Load() == 3, "wildcard runs at emit 3")
	fmt.Printf("emit ok %s\n", evStart)
	drained, err = rt.Drain(64)
	check(err == nil, "drain 3")
	check(drained >= 1, "emit must queue a UI delivery")
	check(c.exact.Load() == 1, "exact never fires again")
	check(c.prefix.Load() == 1, "prefix unchanged")
	check(!c.afterOff.Load(), "no callback after off")
	fmt.Println("drain ok")

	exact, prefix, wild := c.exact.Load(), c.prefix.Load(), c.wildcard.Load()
	afterOff := 0
	if c.afterOff.Load() {
		afterOff = 1
	}
	check(exact == 1 && prefix == 1 && wild == 3 && afterOff == 0, "final counts")
	fmt.Printf("counts ok exact=%d prefix=%d wildcard=%d after-off=%d\n",
		exact, prefix, wild, afterOff)

	// Declared-thread accounting: the wildcard ran synchronously on the
	// calling thread at each emit; the exact and prefix subscriptions ran
	// at drain in the UI-thread role.
	calling, ui := c.calling.Load(), c.ui.Load()
	check(calling == 3, "CALLING-thread subscriber runs per emit")
	check(ui == 2, "UI-thread subscribers run inside drain")
	fmt.Printf("threads ok calling=%d ui=%d\n", calling, ui)
	check(c.badEvent.Load() == 0, "callbacks saw the right event names")

	check(app.Close() == nil, "app close")
	check(rt.Close() == nil, "runtime close")

	if failures != 0 {
		bail()
	}
	fmt.Println("event bus ok")
}
