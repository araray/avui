package host

import (
	"fmt"
	"math"
	"time"
)

// Framed payload families (Schema 4.1 JSON codec): every payload is a JSON
// object with a non-empty $schema identifier. These helpers are
// byte-compatible with encode_ipc_json / decode_ipc_json and the host
// heartbeat helpers in cpp/src/host/protocol.cpp.

// EncodeIPCJSON validates and canonicalizes a framed JSON payload, exactly
// like encode_ipc_json.
func EncodeIPCJSON(payload map[string]any, maxPayload int) ([]byte, error) {
	schema, ok := payload["$schema"].(string)
	if !ok || schema == "" {
		return nil, fmt.Errorf("IPC JSON payload requires a non-empty $schema")
	}
	if err := checkJSONBounds(payload, MaxJSONDepth, MaxJSONNodes); err != nil {
		return nil, err
	}
	encoded, err := MarshalJSON(payload)
	if err != nil {
		return nil, fmt.Errorf("IPC JSON payload cannot be serialized: %w", err)
	}
	if len(encoded) > maxPayload {
		return nil, fmt.Errorf("IPC JSON payload exceeds its bound")
	}
	return encoded, nil
}

// DecodeIPCJSON parses a framed JSON payload with the reference structural
// bounds and the $schema requirement.
func DecodeIPCJSON(payload []byte) (map[string]any, error) {
	value, err := ParseJSON(payload)
	if err != nil {
		return nil, fmt.Errorf("IPC JSON payload is malformed: %w", err)
	}
	object, ok := value.(map[string]any)
	if !ok {
		return nil, fmt.Errorf("IPC JSON payload requires a non-empty $schema")
	}
	schema, ok := object["$schema"].(string)
	if !ok || schema == "" {
		return nil, fmt.Errorf("IPC JSON payload requires a non-empty $schema")
	}
	return object, nil
}

func checkJSONBounds(value any, maxDepth, maxNodes int) error {
	nodes := 0
	var walk func(v any, depth int) error
	walk = func(v any, depth int) error {
		nodes++
		if nodes > maxNodes || depth > maxDepth {
			return fmt.Errorf("IPC JSON payload is not exact bounded JSON")
		}
		switch t := v.(type) {
		case float64:
			if math.IsNaN(t) || math.IsInf(t, 0) {
				return fmt.Errorf("JSON number must be finite")
			}
		case []any:
			for _, item := range t {
				if err := walk(item, depth+1); err != nil {
					return err
				}
			}
		case map[string]any:
			for _, item := range t {
				if err := walk(item, depth+1); err != nil {
					return err
				}
			}
		}
		return nil
	}
	return walk(value, 0)
}

// MakeErrorFrame builds the avui.ipc.error/v1 transport error frame, like
// make_ipc_error_frame.
func MakeErrorFrame(err DecodeError) Frame {
	payload, _ := EncodeIPCJSON(map[string]any{
		"$schema":          "avui.ipc.error/v1",
		"source":           "transport",
		"kind":             err.Code.String(),
		"message":          "malformed IPC frame",
		"traceback_digest": nil,
		"fatal":            err.Fatal,
	}, DefaultMaxFrame-2)
	return Frame{Type: TypeError, Payload: payload}
}

// Heartbeat payload schemas.
const (
	SchemaPing = "avui.ipc.ping/v1"
	SchemaPong = "avui.ipc.pong/v1"
)

// MakeHeartbeatFrame builds a framed avui.ipc.ping/v1 or avui.ipc.pong/v1
// heartbeat, like make_host_heartbeat_frame.
func MakeHeartbeatFrame(kind MessageType, nonce uint64, nowMs int64) Frame {
	schema := SchemaPing
	if kind == TypePong {
		schema = SchemaPong
	}
	payload, _ := EncodeIPCJSON(map[string]any{
		"$schema": schema,
		"nonce":   nonce,
		"ts_ms":   nowMs,
	}, DefaultMaxFrame-2)
	return Frame{Type: kind, Payload: payload}
}

// DecodeHeartbeatNonce validates a heartbeat payload and returns its nonce,
// like decode_host_heartbeat_nonce.
func DecodeHeartbeatNonce(frame Frame) (uint64, error) {
	payload, err := DecodeIPCJSON(frame.Payload)
	if err != nil {
		return 0, err
	}
	expected := SchemaPing
	if frame.Type == TypePong {
		expected = SchemaPong
	}
	if payload["$schema"] != expected {
		return 0, fmt.Errorf("host heartbeat schema mismatch")
	}
	nonce, err := requireUintField(payload, "nonce")
	if err != nil {
		return 0, fmt.Errorf("host heartbeat nonce is missing")
	}
	return nonce, nil
}

// nowMillis is the client's wall clock in the ts_ms domain.
func nowMillis() int64 { return time.Now().UnixMilli() }
