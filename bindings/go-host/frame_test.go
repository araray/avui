package host

import (
	"bytes"
	"testing"
)

func TestFrameRoundTrip(t *testing.T) {
	payload := []byte(`{"$schema":"avui.test/v1"}`)
	encoded, err := EncodeFrame(Frame{Type: TypeHostOp, Payload: payload}, DefaultMaxFrame)
	if err != nil {
		t.Fatal(err)
	}
	// 4-byte big-endian length covers flags+type+payload.
	wantLen := len(payload) + 2
	if int(encoded[0])<<24|int(encoded[1])<<16|int(encoded[2])<<8|int(encoded[3]) != wantLen {
		t.Fatalf("length prefix is wrong: %x", encoded[:4])
	}
	if encoded[4] != 0 || encoded[5] != 0x60 {
		t.Fatalf("flags/type bytes are wrong: %x", encoded[4:6])
	}
	decoder, _ := NewFrameDecoder(DefaultMaxFrame)
	// Feed byte-by-byte: arbitrary chunking must reassemble.
	var frames []Frame
	for i := 0; i < len(encoded); i++ {
		batch := decoder.Feed(encoded[i : i+1])
		if len(batch.Errors) != 0 {
			t.Fatalf("unexpected decode error at byte %d: %v", i, batch.Errors)
		}
		frames = append(frames, batch.Frames...)
	}
	if len(frames) != 1 || !bytes.Equal(frames[0].Payload, payload) ||
		frames[0].Type != TypeHostOp || frames[0].Flags != 0 {
		t.Fatalf("round trip failed: %+v", frames)
	}
}

func TestFrameDecodeFatalLengths(t *testing.T) {
	// Declared length < 2 is unrecoverable (IpcErrorCode::InvalidLength).
	decoder, _ := NewFrameDecoder(DefaultMaxFrame)
	batch := decoder.Feed([]byte{0, 0, 0, 1})
	if len(batch.Errors) != 1 || batch.Errors[0].Code != ErrInvalidLength ||
		!batch.Errors[0].Fatal || !decoder.Fatal() {
		t.Fatalf("undersize length must be fatal: %+v", batch.Errors)
	}
	// Once fatal, the decoder latches.
	if batch := decoder.Feed([]byte{0, 0, 0, 2, 0, 0x60}); len(batch.Frames) != 0 {
		t.Fatal("a latched decoder must ignore further bytes")
	}

	// Declared length beyond max_frame is unrecoverable (OversizeFrame).
	decoder, _ = NewFrameDecoder(1024)
	batch = decoder.Feed([]byte{0x7f, 0xff, 0xff, 0xff})
	if len(batch.Errors) != 1 || batch.Errors[0].Code != ErrOversizeFrame ||
		!batch.Errors[0].Fatal {
		t.Fatalf("oversize length must be fatal: %+v", batch.Errors)
	}
	counters := decoder.Counters()
	if counters.Oversize != 1 || counters.Malformed != 1 {
		t.Fatalf("counters: %+v", counters)
	}
}

func TestFrameDecodeRecoverable(t *testing.T) {
	decoder, _ := NewFrameDecoder(DefaultMaxFrame)
	valid, _ := EncodeFrame(Frame{Type: TypePing, Payload: []byte("x")}, DefaultMaxFrame)
	// Reserved flag bits: frame skipped, connection usable.
	reserved := []byte{0, 0, 0, 2, 0x80, byte(TypePing)}
	// Unknown type: frame skipped, connection usable.
	unknown := []byte{0, 0, 0, 2, 0, 0x7f}
	batch := decoder.Feed(append(append(reserved, unknown...), valid...))
	if len(batch.Errors) != 2 || batch.Errors[0].Code != ErrReservedFlags ||
		batch.Errors[1].Code != ErrUnknownType {
		t.Fatalf("recoverable errors: %+v", batch.Errors)
	}
	if len(batch.Frames) != 1 || batch.Frames[0].Type != TypePing {
		t.Fatalf("the valid frame must survive: %+v", batch.Frames)
	}
	if decoder.Fatal() {
		t.Fatal("recoverable errors must not latch the decoder")
	}
}

func TestEncodeFrameValidation(t *testing.T) {
	if _, err := EncodeFrame(Frame{Type: 0x7f}, DefaultMaxFrame); err == nil {
		t.Fatal("unknown message type must fail to encode")
	}
	if _, err := EncodeFrame(Frame{Type: TypePing, Flags: 0x02}, DefaultMaxFrame); err == nil {
		t.Fatal("reserved flag bits must fail to encode")
	}
	if _, err := EncodeFrame(Frame{Type: TypePing, Payload: make([]byte, 64)}, 32); err == nil {
		t.Fatal("payload beyond max_frame must fail to encode")
	}
	if _, err := NewFrameDecoder(1); err == nil {
		t.Fatal("max_frame below 2 must be rejected")
	}
}

func TestHeartbeatCodec(t *testing.T) {
	frame := MakeHeartbeatFrame(TypePing, 42, 1725)
	nonce, err := DecodeHeartbeatNonce(frame)
	if err != nil || nonce != 42 {
		t.Fatalf("nonce=%d err=%v", nonce, err)
	}
	// A pong payload under the ping schema check must mismatch.
	pong := MakeHeartbeatFrame(TypePong, 42, 1725)
	if _, err := DecodeHeartbeatNonce(Frame{Type: TypePing, Payload: pong.Payload}); err == nil {
		t.Fatal("schema mismatch must fail")
	}
}

func TestParseJSONStrictness(t *testing.T) {
	if _, err := ParseJSON([]byte(`{"a":1,"a":2}`)); err == nil {
		t.Fatal("duplicate keys must be rejected")
	}
	if _, err := ParseJSON([]byte{'{', 0xff, '}'}); err == nil {
		t.Fatal("invalid UTF-8 must be rejected")
	}
	if _, err := ParseJSON([]byte(`{"a":1} trailing`)); err == nil {
		t.Fatal("trailing data must be rejected")
	}
	// Depth bound.
	deep := bytes.Repeat([]byte("["), MaxJSONDepth+2)
	if _, err := ParseJSON(deep); err == nil {
		t.Fatal("deeply nested documents must be rejected")
	}
}

func TestMarshalJSONCanonical(t *testing.T) {
	encoded, err := MarshalJSON(map[string]any{
		"b": []any{int64(1), true, nil},
		"a": "héllo→\t\"\\",
	})
	if err != nil {
		t.Fatal(err)
	}
	want := `{"a":"héllo→\t\"\\","b":[1,true,null]}`
	if string(encoded) != want {
		t.Fatalf("canonical encoding:\n got: %s\nwant: %s", encoded, want)
	}
}
