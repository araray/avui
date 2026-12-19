// avui_c embedding example 01 of 05: boot probe (AVUI-ABI-001…009).
//
// Probes the boot path a binding touches first: the packed ABI version and
// header/library compatibility, runtime creation with an explicit
// application id, the owned app-id round trip (byte equality over the
// length), the fresh runtime's empty-queue drain, and parent-first
// destruction — the untracked app handle is verified to detach with the
// structured abi.handle_detached error before the destroyed line is claimed.
//
// Run from bindings/go-cgo:
//
//	go run ./examples/01_boot_probe
package main

import (
	"errors"
	"fmt"
	"os"

	avui "avui/bindings/go-cgo"
)

const appID = "avui-examples/boot-probe"

var failures int

func check(cond bool, what string) {
	if !cond {
		failures++
		fmt.Fprintf(os.Stderr, "FAIL 01_boot_probe: %s\n", what)
	}
}

func bail() {
	fmt.Fprintf(os.Stderr, "%d boot-probe check(s) failed\n", failures)
	os.Exit(1)
}

func main() {
	fmt.Println("avui boot probe")

	major, minor := avui.ABIVersion()
	packed := major<<16 | minor
	hdrMajor, hdrMinor := avui.CompiledABIVersion()
	check(packed == 65536, "packed ABI version must be 1.0")
	check(packed == hdrMajor<<16|hdrMinor, "library must report the compiled ABI version")
	check(major == hdrMajor && minor == hdrMinor, "decoded ABI version must be 1.0")
	fmt.Printf("abi ok packed=%d major=%d minor=%d\n", packed, major, minor)

	// The loaded library reports the same major/minor as the headers this
	// consumer compiled against, so the two are binary-compatible.
	check(avui.CheckABI() == nil, "loaded library must be ABI-compatible")
	fmt.Printf("compatibility ok runtime=%d.%d\n", major, minor)

	rt, err := avui.NewRuntime(&avui.RuntimeOptions{AppID: appID})
	check(err == nil, "runtime create")
	check(rt != nil, "runtime handle")
	if rt == nil {
		bail()
	}
	fmt.Println("runtime ok created")

	id, err := rt.AppID()
	check(err == nil, "app id copy")
	check(len(id) == len(appID), "app id length")
	check(id == appID, "app id roundtrip must be byte-exact")
	fmt.Printf("app-id ok roundtrip %s\n", id)

	drained, err := rt.Drain(64)
	check(err == nil, "fresh runtime drain")
	check(drained == 0, "a fresh runtime must have an empty queue")
	fmt.Printf("drain ok messages=%d\n", drained)

	// Parent-first destruction: borrow the app handle untracked, destroy the
	// runtime, then verify the orphaned handle fails with the structured
	// detach error. A tracked handle would have been released by
	// Runtime.Close first and would only report ErrClosed.
	app, err := rt.AppUntracked()
	check(err == nil, "untracked app handle")
	check(app != nil, "app handle non-nil")
	if app == nil {
		bail()
	}
	check(rt.Close() == nil, "parent-first runtime close")

	emitErr := app.Emit("boot.orphan")
	var aerr *avui.Error
	check(errors.As(emitErr, &aerr), "emit on the orphaned handle must fail structured")
	if aerr != nil {
		check(aerr.Status == avui.StatusError, "detach status")
		check(aerr.CodeString == "abi.handle_detached", "detach code string")
	}
	fmt.Println("runtime ok destroyed")
	check(app.Close() == nil, "app destroy on the detached handle")

	if failures != 0 {
		bail()
	}
	fmt.Println("boot probe ok")
}
