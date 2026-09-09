package host

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"os"
	"testing"
)

// Byte-parity corpus: every case was encoded by the C++ reference
// implementation (scripts/gen-corpus.sh); the Go codec must reproduce the
// exact bytes and decode them into the exact fields.

type corpusCase struct {
	Name       string         `json:"name"`
	Kind       string         `json:"kind"`
	PayloadHex string         `json:"payload_hex"`
	FrameHex   string         `json:"frame_hex"`
	Fields     map[string]any `json:"fields"`
}

type corpusFile struct {
	Schema   string       `json:"schema"`
	Protocol string       `json:"protocol"`
	Cases    []corpusCase `json:"cases"`
}

func loadCorpus(t *testing.T) corpusFile {
	t.Helper()
	data, err := os.ReadFile("testdata/corpus/wire.json")
	if err != nil {
		t.Fatalf("corpus missing (run scripts/gen-corpus.sh): %v", err)
	}
	var corpus corpusFile
	if err := json.Unmarshal(data, &corpus); err != nil {
		t.Fatalf("corpus is not valid JSON: %v", err)
	}
	if corpus.Schema != "avui.go-host.corpus/v1" {
		t.Fatalf("unsupported corpus schema %q", corpus.Schema)
	}
	return corpus
}

func mustHex(t *testing.T, text string) []byte {
	t.Helper()
	decoded, err := hex.DecodeString(text)
	if err != nil {
		t.Fatalf("corpus hex is invalid: %v", err)
	}
	return decoded
}

func TestCorpusByteParity(t *testing.T) {
	corpus := loadCorpus(t)
	if len(corpus.Cases) == 0 {
		t.Fatal("corpus has no cases")
	}
	for _, entry := range corpus.Cases {
		t.Run(entry.Name, func(t *testing.T) {
			payload := mustHex(t, entry.PayloadHex)
			frameBytes := mustHex(t, entry.FrameHex)

			// Decode direction: the C++ frame bytes decode into the C++
			// frame and payload.
			decoder, err := NewFrameDecoder(DefaultMaxFrame)
			if err != nil {
				t.Fatal(err)
			}
			batch := decoder.Feed(frameBytes)
			if len(batch.Errors) != 0 || len(batch.Frames) != 1 {
				t.Fatalf("decode: frames=%d errors=%v", len(batch.Frames), batch.Errors)
			}
			if !bytes.Equal(batch.Frames[0].Payload, payload) {
				t.Fatal("decoded payload differs from the corpus")
			}

			// Canonical round-trip: re-marshalling the parsed payload must
			// reproduce the reference bytes exactly.
			if len(payload) > 0 {
				parsed, err := ParseJSON(payload)
				if err != nil {
					t.Fatalf("reference payload does not parse: %v", err)
				}
				remarshalled, err := MarshalJSON(parsed)
				if err != nil {
					t.Fatalf("reference payload does not re-marshal: %v", err)
				}
				if !bytes.Equal(remarshalled, payload) {
					t.Fatalf("canonical round-trip differs:\n go: %s\nc++: %s",
						remarshalled, payload)
				}
			}

			// Encode direction: typed constructors reproduce the bytes.
			verifyEncodeParity(t, entry, payload, frameBytes)
		})
	}
}

func verifyEncodeParity(t *testing.T, entry corpusCase, payload, frameBytes []byte) {
	t.Helper()
	fields := entry.Fields
	fieldString := func(key string) string {
		value, _ := fields[key].(string)
		return value
	}
	fieldStrings := func(key string) []string {
		list, _ := fields[key].([]any)
		out := make([]string, 0, len(list))
		for _, item := range list {
			text, _ := item.(string)
			out = append(out, text)
		}
		return out
	}

	var frame Frame
	switch entry.Kind {
	case "hello":
		encoded, err := EncodeHello(Hello{
			Role:         fieldString("role"),
			PeerID:       fieldString("peer_id"),
			PID:          int64(fields["pid"].(float64)),
			Protocol:     HostProtocolVersion,
			Capabilities: fieldStrings("capabilities"),
		})
		if err != nil {
			t.Fatalf("EncodeHello: %v", err)
		}
		if !bytes.Equal(encoded, payload) {
			t.Fatalf("HELLO parity:\n go: %s\nc++: %s", encoded, payload)
		}
		frame = Frame{Type: TypeHello, Payload: encoded}
	case "welcome":
		encoded, err := EncodeWelcome(Welcome{
			Protocol:     HostProtocolVersion,
			Codec:        fieldString("codec"),
			Compression:  fields["compression"].(bool),
			RunID:        fieldString("run_id"),
			ThemeDigest:  fieldString("theme_digest"),
			Capabilities: fieldStrings("capabilities"),
		})
		if err != nil {
			t.Fatalf("EncodeWelcome: %v", err)
		}
		if !bytes.Equal(encoded, payload) {
			t.Fatalf("WELCOME parity:\n go: %s\nc++: %s", encoded, payload)
		}
		// Decode direction, strictly.
		welcome, err := DecodeWelcome(payload)
		if err != nil {
			t.Fatalf("DecodeWelcome: %v", err)
		}
		if welcome.Protocol != HostProtocolVersion || welcome.Codec != "json" ||
			welcome.RunID != fieldString("run_id") {
			t.Fatalf("WELCOME decode mismatch: %+v", welcome)
		}
		frame = Frame{Type: TypeWelcome, Payload: encoded}
	case "ping", "pong":
		kind := TypePing
		if entry.Kind == "pong" {
			kind = TypePong
		}
		nonce := uint64(fields["nonce"].(float64))
		tsMs := int64(fields["ts_ms"].(float64))
		frame = MakeHeartbeatFrame(kind, nonce, tsMs)
		if !bytes.Equal(frame.Payload, payload) {
			t.Fatalf("heartbeat parity:\n go: %s\nc++: %s", frame.Payload, payload)
		}
		decoded, err := DecodeHeartbeatNonce(batch0Frame(t, frameBytes))
		if err != nil || decoded != nonce {
			t.Fatalf("heartbeat decode: nonce=%d err=%v", decoded, err)
		}
	case "error":
		frame = MakeErrorFrame(DecodeError{Code: ErrOversizeFrame, Fatal: true})
		if !bytes.Equal(frame.Payload, payload) {
			t.Fatalf("error-frame parity:\n go: %s\nc++: %s", frame.Payload, payload)
		}
	case "hostop-request":
		envelope := Envelope{
			ID:              fieldString("id"),
			Method:          fieldString("method"),
			Target:          fieldString("target"),
			TraceID:         fieldString("traceId"),
			CapabilityToken: fieldString("capabilityToken"),
			SessionID:       fieldString("sessionId"),
		}
		if _, ok := fields["timeoutMs"]; ok {
			envelope.TimeoutMs = uint32(fields["timeoutMs"].(float64))
		}
		if entry.Name == "hostop-request" {
			envelope.Arguments = map[string]any{}
		} else {
			envelope.Arguments = map[string]any{"name": "enabled", "value": true}
			envelope.CancellationToken = fieldString("cancellationToken")
			envelope.IdempotencyKey = fieldString("idempotencyKey")
		}
		encoded, err := EncodeHostOpRequest(envelope, DefaultMaxEnvelopeBytes)
		if err != nil {
			t.Fatalf("EncodeHostOpRequest: %v", err)
		}
		if !bytes.Equal(encoded, payload) {
			t.Fatalf("HOST_OP request parity:\n go: %s\nc++: %s", encoded, payload)
		}
		frame = Frame{Type: TypeHostOp, Payload: encoded}
	case "hostop-outcome":
		outcome, err := DecodeHostOpOutcome(payload, DefaultMaxEnvelopeBytes)
		if err != nil {
			t.Fatalf("DecodeHostOpOutcome: %v", err)
		}
		if outcome.ID != fieldString("id") || outcome.TraceID != fieldString("traceId") {
			t.Fatalf("outcome decode mismatch: %+v", outcome)
		}
		terminal, ok := fields["terminal"].(bool)
		if ok && terminal != OutcomeIsTerminal(outcome) {
			t.Fatalf("terminality mismatch: outcome=%+v", outcome)
		}
		if !ok && !OutcomeIsTerminal(outcome) {
			t.Fatal("terminal outcomes must retire the operation")
		}
		reencoded, err := EncodeHostOpOutcome(outcome, DefaultMaxEnvelopeBytes)
		if err != nil {
			t.Fatalf("EncodeHostOpOutcome: %v", err)
		}
		if !bytes.Equal(reencoded, payload) {
			t.Fatalf("HOST_OP outcome parity:\n go: %s\nc++: %s", reencoded, payload)
		}
		frame = Frame{Type: TypeHostOp, Payload: reencoded}
	case "event":
		// Byte parity for the event payload is covered by the canonical
		// round-trip above (Unicode passthrough, escaping).
		frame = batch0Frame(t, frameBytes)
	case "host-lost":
		lost := HostLostError("child exited")
		if lost.Code != fieldString("code") || lost.Category != fieldString("category") ||
			lost.Retryable != fields["retryable"].(bool) ||
			lost.Message != fieldString("message") {
			t.Fatalf("host.lost projection mismatch: %+v vs %v", lost, fields)
		}
		frame = Frame{Type: TypeError, Payload: nil}
	default:
		t.Fatalf("unknown corpus kind %q", entry.Kind)
	}

	encoded, err := EncodeFrame(frame, DefaultMaxFrame)
	if err != nil {
		t.Fatalf("EncodeFrame: %v", err)
	}
	if !bytes.Equal(encoded, frameBytes) {
		t.Fatalf("frame parity:\n go: %x\nc++: %x", encoded, frameBytes)
	}
}

func batch0Frame(t *testing.T, frameBytes []byte) Frame {
	t.Helper()
	decoder, _ := NewFrameDecoder(DefaultMaxFrame)
	batch := decoder.Feed(frameBytes)
	if len(batch.Frames) != 1 {
		t.Fatal("expected exactly one frame")
	}
	return batch.Frames[0]
}
