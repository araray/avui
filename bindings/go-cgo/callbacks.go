package avui

/*
#include <stddef.h>
#include <stdint.h>
*/
import "C"

import (
	"runtime/cgo"
	"sync"
	"sync/atomic"
	"unsafe"
)

// This file holds the cgo export trampolines. Per the //export rules the
// preamble above carries declarations only; the function-pointer plumbing
// lives in cgo.go.
//
// Handle discipline (runtime/cgo.Handle rules): a handle is created at
// subscription/registration time, passed through the ABI as user_data, and
// deleted only after the matching avui_off_event / avui_app_destroy /
// avui_runtime_destroy has returned — the C ABI guarantees no callback is
// in flight or will ever run after those entry points return, so a deleted
// handle can never be dereferenced by the trampoline.

// callbackPanicHandler receives panics recovered inside event/log
// callbacks. A Go panic must never propagate out of a cgo export (the C++
// boundary cannot see it and the process would die); trampolines recover,
// count, and forward to this handler instead.
var callbackPanicHandler struct {
	sync.RWMutex
	fn func(recovered any)
}

var callbackPanicCount atomic.Int64

// SetCallbackPanicHandler installs the handler for panics recovered inside
// event and log callbacks; nil restores the default (recover and count
// only). CallbackPanicCount reports how many panics have been contained.
func SetCallbackPanicHandler(h func(recovered any)) {
	callbackPanicHandler.Lock()
	callbackPanicHandler.fn = h
	callbackPanicHandler.Unlock()
}

// CallbackPanicCount reports how many callback panics the trampolines have
// contained since process start.
func CallbackPanicCount() int64 { return callbackPanicCount.Load() }

func recoverCallbackPanic() {
	r := recover()
	if r == nil {
		return
	}
	callbackPanicCount.Add(1)
	callbackPanicHandler.RLock()
	h := callbackPanicHandler.fn
	callbackPanicHandler.RUnlock()
	if h != nil {
		h(r)
	}
}

//export avuiGoEventTrampoline
func avuiGoEventTrampoline(userData unsafe.Pointer, event *C.char, eventLen C.size_t) {
	defer recoverCallbackPanic()
	fn, ok := cgo.Handle(userData).Value().(func(string))
	if !ok {
		return
	}
	fn(goStringN(event, eventLen))
}

//export avuiGoLogTrampoline
func avuiGoLogTrampoline(userData unsafe.Pointer, level C.int32_t, message *C.char, messageLen C.size_t) {
	defer recoverCallbackPanic()
	fn, ok := cgo.Handle(userData).Value().(func(LogLevel, string))
	if !ok {
		return
	}
	fn(LogLevel(level), goStringN(message, messageLen))
}
