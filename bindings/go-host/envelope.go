package host

import (
	"fmt"
	"strings"
)

// HOST_OP payloads: the canonical avui.control/v1 operation envelope
// (Schema 11.1) framed verbatim, and the Schema 11.1 outcome document.
// Byte-compatible with encode_host_op_request / decode_host_op_outcome in
// cpp/src/host/protocol.cpp. The Go client validates the fields it owns;
// catalog membership, target-class admission, and grant enforcement stay
// server-side (the host answers violations with structured errors).

// Envelope bounds (control/capability_profile.hpp).
const (
	ControlEnvelopeSchema    = "avui.control/v1"
	DefaultMaxEnvelopeBytes  = 256 * 1024
	MinimumTimeoutMs         = 500
	MaximumTimeoutMs         = 300000
	maxTextCharacters        = 256
	maxTargetCharacters      = 4096
	maxOutcomeIDBytes        = 256
	maxOutcomeTraceBytes     = 256
	maxOutcomeErrorTextBytes = 16 * 1024
)

// Envelope is one avui.control/v1 operation envelope.
type Envelope struct {
	ID                string
	Method            string
	Target            string
	Arguments         map[string]any
	TraceID           string
	CapabilityToken   string // optional
	SessionID         string // optional
	TimeoutMs         uint32 // optional, 0 = absent
	CancellationToken string // optional
	IdempotencyKey    string // optional
}

func validEnvelopeText(value string, maxChars int) bool {
	return value != "" && !strings.ContainsRune(value, 0) &&
		len([]rune(value)) <= maxChars
}

// EncodeHostOpRequest validates and canonicalizes the envelope into the
// exact bytes a HOST_OP frame carries, byte-identical to
// encode_host_op_request.
func EncodeHostOpRequest(envelope Envelope, maxBytes int) ([]byte, error) {
	if maxBytes < 1024 {
		return nil, fmt.Errorf("max_bytes must be at least 1024")
	}
	if !validEnvelopeText(envelope.ID, maxTextCharacters) {
		return nil, fmt.Errorf("id must be bounded non-empty text")
	}
	if !validEnvelopeText(envelope.Method, maxTextCharacters) {
		return nil, fmt.Errorf("method must be bounded non-empty text")
	}
	if !validEnvelopeText(envelope.Target, maxTargetCharacters) {
		return nil, fmt.Errorf("target must be bounded non-empty text")
	}
	if !validEnvelopeText(envelope.TraceID, maxTextCharacters) {
		return nil, fmt.Errorf("traceId must be bounded non-empty text")
	}
	for _, optional := range []string{envelope.CapabilityToken, envelope.SessionID,
		envelope.CancellationToken, envelope.IdempotencyKey} {
		if optional != "" && !validEnvelopeText(optional, maxTextCharacters) {
			return nil, fmt.Errorf("optional envelope fields must be bounded non-empty text")
		}
	}
	if envelope.TimeoutMs != 0 &&
		(envelope.TimeoutMs < MinimumTimeoutMs || envelope.TimeoutMs > MaximumTimeoutMs) {
		return nil, fmt.Errorf("timeoutMs must be an integer in [500, 300000]")
	}
	arguments := envelope.Arguments
	if arguments == nil {
		arguments = map[string]any{}
	}
	document := map[string]any{
		"envelope":  ControlEnvelopeSchema,
		"id":        envelope.ID,
		"method":    envelope.Method,
		"target":    envelope.Target,
		"arguments": arguments,
		"traceId":   envelope.TraceID,
	}
	if envelope.CapabilityToken != "" {
		document["capabilityToken"] = envelope.CapabilityToken
	}
	if envelope.SessionID != "" {
		document["sessionId"] = envelope.SessionID
	}
	if envelope.TimeoutMs != 0 {
		document["timeoutMs"] = int64(envelope.TimeoutMs)
	}
	if envelope.CancellationToken != "" {
		document["cancellationToken"] = envelope.CancellationToken
	}
	if envelope.IdempotencyKey != "" {
		document["idempotencyKey"] = envelope.IdempotencyKey
	}
	encoded, err := MarshalJSON(document)
	if err != nil {
		return nil, err
	}
	if len(encoded) > maxBytes {
		return nil, fmt.Errorf("envelope exceeds configured byte ceiling")
	}
	return encoded, nil
}

// OperationError is a client-facing structured operation failure (the
// Schema 12.1 protocol projection; HostOperationError in the reference).
type OperationError struct {
	Code      string
	Category  string
	Retryable bool
	Message   string
	Context   map[string]any // optional
}

func (e *OperationError) Error() string {
	return e.Category + "/" + e.Code + ": " + e.Message
}

// Outcome is one HOST_OP outcome as delivered to a completion
// (HostOperationResult). Watch subscriptions and consent-gated operations
// may produce several outcomes per operation id; terminal outcomes retire
// the operation.
type Outcome struct {
	ID      string
	TraceID string
	Result  map[string]any // exactly one of Result/Error is set
	Error   *OperationError
}

// OK reports whether the outcome carries a result.
func (o Outcome) OK() bool { return o.Result != nil }

// HostLost identity (spec file 16 Table 17.16): category io, code
// host.lost, session-terminal, never retryable.
const (
	HostLostCode     = "host.lost"
	HostLostCategory = "io"
)

const maxHostLostReasonBytes = 256

// HostLostError builds the deterministic loss error (AVUI-ABI-016), like
// host_lost_error.
func HostLostError(reason string) *OperationError {
	if len(reason) > maxHostLostReasonBytes {
		reason = reason[:maxHostLostReasonBytes]
	}
	return &OperationError{
		Code:     HostLostCode,
		Category: HostLostCategory,
		Message:  "avui-host connection lost: " + reason,
	}
}

// IsHostLost reports whether an outcome is the structured host.lost error.
func IsHostLost(outcome Outcome) bool {
	return outcome.Error != nil && outcome.Error.Code == HostLostCode &&
		outcome.Error.Category == HostLostCategory
}

// ConsentRequiredCode is the non-terminal consent notification of the
// consent-gated flow.
const ConsentRequiredCode = "consent.required"

// OutcomeIsTerminal reports whether an outcome retires its operation, like
// host_outcome_is_terminal: consent.required errors and watch stream items
// (a subscriptionId-bearing result) leave the operation outstanding.
func OutcomeIsTerminal(outcome Outcome) bool {
	if outcome.Error != nil {
		return outcome.Error.Code != ConsentRequiredCode
	}
	if outcome.Result != nil {
		if _, streaming := outcome.Result["subscriptionId"]; streaming {
			return false
		}
	}
	return true
}

// EncodeHostOpOutcome canonicalizes an outcome document (used by test
// loopback servers; clients decode), byte-identical to
// encode_host_op_outcome.
func EncodeHostOpOutcome(outcome Outcome, maxBytes int) ([]byte, error) {
	document := map[string]any{"id": outcome.ID, "traceId": outcome.TraceID}
	if outcome.Result != nil {
		document["result"] = outcome.Result
	} else if outcome.Error != nil {
		errorDocument := map[string]any{
			"code":      outcome.Error.Code,
			"category":  outcome.Error.Category,
			"retryable": outcome.Error.Retryable,
			"message":   outcome.Error.Message,
		}
		if outcome.Error.Context != nil {
			errorDocument["context"] = outcome.Error.Context
		}
		document["error"] = errorDocument
	} else {
		return nil, fmt.Errorf("host outcome requires exactly one of result/error")
	}
	encoded, err := MarshalJSON(document)
	if err != nil {
		return nil, err
	}
	if len(encoded) > maxBytes {
		return nil, fmt.Errorf("host outcome exceeds the bounded envelope size")
	}
	return encoded, nil
}

// DecodeHostOpOutcome parses a HOST_OP outcome payload, like
// decode_host_op_outcome: a JSON object with id, traceId, and exactly one
// of result/error.
func DecodeHostOpOutcome(payload []byte, maxBytes int) (Outcome, error) {
	if len(payload) > maxBytes {
		return Outcome{}, fmt.Errorf("host outcome exceeds the bounded envelope size")
	}
	value, err := ParseJSON(payload)
	if err != nil {
		return Outcome{}, fmt.Errorf("host outcome is not valid JSON")
	}
	document, err := requireObject(value, "host outcome")
	if err != nil {
		return Outcome{}, err
	}
	var outcome Outcome
	if outcome.ID, err = requireStringField(document, "id", maxOutcomeIDBytes); err != nil {
		return Outcome{}, err
	}
	if outcome.TraceID, err = requireStringField(document, "traceId", maxOutcomeTraceBytes); err != nil {
		return Outcome{}, err
	}
	_, hasResult := document["result"]
	_, hasError := document["error"]
	if hasResult == hasError {
		return Outcome{}, fmt.Errorf("host outcome requires exactly one of result/error")
	}
	if hasResult {
		result, ok := document["result"].(map[string]any)
		if !ok {
			return Outcome{}, fmt.Errorf("host outcome result must be an object")
		}
		outcome.Result = result
		return outcome, nil
	}
	errorDocument, ok := document["error"].(map[string]any)
	if !ok {
		return Outcome{}, fmt.Errorf("host outcome error must be an object")
	}
	operationError := &OperationError{}
	if operationError.Code, err = requireStringField(errorDocument, "code", maxOutcomeErrorTextBytes); err != nil {
		return Outcome{}, err
	}
	if operationError.Category, err = requireStringField(errorDocument, "category", maxOutcomeErrorTextBytes); err != nil {
		return Outcome{}, err
	}
	if operationError.Message, err = requireStringField(errorDocument, "message", maxOutcomeErrorTextBytes); err != nil {
		return Outcome{}, err
	}
	retryable, ok := errorDocument["retryable"].(bool)
	if !ok {
		return Outcome{}, fmt.Errorf("host outcome error field 'retryable' is missing")
	}
	operationError.Retryable = retryable
	if context, present := errorDocument["context"]; present {
		contextObject, ok := context.(map[string]any)
		if !ok {
			return Outcome{}, fmt.Errorf("host outcome error context must be an object")
		}
		operationError.Context = contextObject
	}
	outcome.Error = operationError
	return outcome, nil
}

// GrantCapabilityPrefix prefixes HELLO capability strings requesting
// control-plane grants (protocol.hpp: kHostGrantCapabilityPrefix).
const GrantCapabilityPrefix = "grant:"

// GrantCapabilities is the full host-mode grant capability offer set, like
// host_all_grant_capabilities: every GrantId valid for a session
// activation, wildcard-qualified. config.reload is deliberately absent.
var GrantCapabilities = []string{
	"grant:tree.read",
	"grant:state.read",
	"grant:command.invoke",
	"grant:property.write",
	"grant:input.inject",
	"grant:provider.exec",
	"grant:fs.read",
	"grant:fs.write",
	"grant:net.access",
	"grant:secret.reveal",
	"grant:data.export",
	"grant:lifecycle.control",
	"grant:approval.manage",
}

// IsGrantCapability reports whether a capability string is a known
// grant-requesting capability.
func IsGrantCapability(capability string) bool {
	for _, candidate := range GrantCapabilities {
		if capability == candidate {
			return true
		}
	}
	return false
}
