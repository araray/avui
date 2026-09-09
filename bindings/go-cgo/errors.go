package avui

import (
	"errors"
	"fmt"
)

// Status is the avui_status return classification of the C ABI.
type Status int32

const (
	StatusOK Status = iota
	// StatusError is a domain/runtime failure; the Error projection is filled.
	StatusError
	// StatusInvalidArgument is a boundary contract violation (nil out
	// pointer, bad struct size, invalid UTF-8).
	StatusInvalidArgument
	// StatusFatal is an unrecoverable failure; afterwards only Close remains
	// meaningful for the involved handles.
	StatusFatal
)

func (s Status) String() string {
	switch s {
	case StatusOK:
		return "ok"
	case StatusError:
		return "error"
	case StatusInvalidArgument:
		return "invalid_argument"
	case StatusFatal:
		return "fatal"
	}
	return fmt.Sprintf("status(%d)", int32(s))
}

// Category is the closed avui_error_category set of Schema 12.1.
type Category int32

const (
	CategoryRuntime Category = iota
	CategoryConfig
	CategoryProtocol
	CategoryIO
	CategoryCapability
)

func (c Category) String() string {
	switch c {
	case CategoryRuntime:
		return "runtime"
	case CategoryConfig:
		return "config"
	case CategoryProtocol:
		return "protocol"
	case CategoryIO:
		return "io"
	case CategoryCapability:
		return "capability"
	}
	return fmt.Sprintf("category(%d)", int32(c))
}

// Cause is one entry of the sanitized cause chain, outermost first,
// matching the avui.error/v1 causeChain order.
type Cause struct {
	Type    string
	Message string
}

// Error is the Go projection of the Schema 12.1 structured error object.
// CodeString is the authoritative dotted code text; Code is its stable
// string-mapped numeric form (FNV-1a, 0 means "no error").
type Error struct {
	Status      Status
	Code        int32
	CodeString  string
	Category    Category
	Retryable   bool
	Fatal       bool
	Message     string
	ContextJSON string // optional JSON object; empty when absent
	Causes      []Cause
}

func (e *Error) Error() string {
	if e.CodeString != "" {
		return fmt.Sprintf("avui: %s: %s", e.CodeString, e.Message)
	}
	return fmt.Sprintf("avui: %s: %s", e.Status, e.Message)
}

// ErrClosed is returned by any method on a handle whose Close (or whose
// parent's Close) has already run.
var ErrClosed = errors.New("avui: handle is closed")

// ErrConcurrentDrain is returned by Runtime.Drain when another Drain is
// already in flight; the C ABI forbids concurrent drains.
var ErrConcurrentDrain = errors.New("avui: concurrent drain")
