package host

import (
	"encoding/binary"
	"fmt"
)

// Schema 4.1 framed-envelope transport primitives (AVUI-RUN-018/019/022/023),
// byte-compatible with cpp/src/runtime/ipc.cpp.
//
// Wire layout: a 4-byte big-endian length covering flags+type+payload (so
// the minimum declared length is 2), one flags byte (0x01 = compressed; all
// other bits reserved), one message-type byte, then the payload.

// MessageType is the framed-envelope message type byte.
type MessageType uint8

const (
	TypeHello     MessageType = 0x01
	TypeWelcome   MessageType = 0x02
	TypePing      MessageType = 0x03
	TypePong      MessageType = 0x04
	TypeVMFull    MessageType = 0x10
	TypeVMDelta   MessageType = 0x11
	TypeVMRequest MessageType = 0x12
	TypeEvent     MessageType = 0x20
	TypeSubscribe MessageType = 0x21
	TypeControl   MessageType = 0x30
	TypeStateSave MessageType = 0x31
	TypeStateLoad MessageType = 0x32
	TypeLog       MessageType = 0x40
	TypeMetric    MessageType = 0x41
	TypeError     MessageType = 0x50
	TypeHostOp    MessageType = 0x60
)

const flagCompressed = 0x01

// typeName mirrors to_string(IpcMessageType).
func (t MessageType) String() string {
	switch t {
	case TypeHello:
		return "HELLO"
	case TypeWelcome:
		return "WELCOME"
	case TypePing:
		return "PING"
	case TypePong:
		return "PONG"
	case TypeVMFull:
		return "VM_FULL"
	case TypeVMDelta:
		return "VM_DELTA"
	case TypeVMRequest:
		return "VM_REQUEST"
	case TypeEvent:
		return "EVENT"
	case TypeSubscribe:
		return "SUBSCRIBE"
	case TypeControl:
		return "CONTROL"
	case TypeStateSave:
		return "STATE_SAVE"
	case TypeStateLoad:
		return "STATE_LOAD"
	case TypeLog:
		return "LOG"
	case TypeMetric:
		return "METRIC"
	case TypeError:
		return "ERROR"
	case TypeHostOp:
		return "HOST_OP"
	}
	return "UNKNOWN"
}

func knownMessageType(code uint8) bool {
	switch code {
	case 0x01, 0x02, 0x03, 0x04, 0x10, 0x11, 0x12, 0x20, 0x21, 0x30, 0x31,
		0x32, 0x40, 0x41, 0x50, 0x60:
		return true
	}
	return false
}

// Frame is one decoded framed envelope.
type Frame struct {
	Flags   uint8
	Type    MessageType
	Payload []byte
}

// Compressed reports the negotiated-compression flag bit.
func (f Frame) Compressed() bool { return f.Flags&flagCompressed != 0 }

// ErrorCode classifies framing violations (to_string(IpcErrorCode)).
type ErrorCode uint8

const (
	ErrInvalidLength ErrorCode = iota
	ErrOversizeFrame
	ErrReservedFlags
	ErrUnknownType
	ErrInvalidPayload
)

func (c ErrorCode) String() string {
	switch c {
	case ErrInvalidLength:
		return "invalid-length"
	case ErrOversizeFrame:
		return "oversize-frame"
	case ErrReservedFlags:
		return "reserved-flags"
	case ErrUnknownType:
		return "unknown-type"
	case ErrInvalidPayload:
		return "invalid-payload"
	}
	return "unknown"
}

// DecodeError is one framing violation. Fatal errors end the connection;
// non-fatal ones skip the offending frame and are answered with an ERROR
// frame while the connection stays usable (AVUI-RUN-023).
type DecodeError struct {
	Code  ErrorCode
	Fatal bool
}

// DecoderCounters mirror IpcDecoderCounters.
type DecoderCounters struct {
	BytesReceived uint64
	FramesDecoded uint64
	Malformed     uint64
	Oversize      uint64
	ReservedFlags uint64
	UnknownTypes  uint64
}

// Frame bounds (IpcFrameDecoder).
const (
	DefaultMaxFrame  = 32 * 1024 * 1024
	AbsoluteMaxFrame = 0xffffffff
)

// EncodeFrame serializes one frame, byte-identical to encode_ipc_frame.
func EncodeFrame(frame Frame, maxFrame int) ([]byte, error) {
	if maxFrame < 2 || maxFrame > AbsoluteMaxFrame {
		return nil, fmt.Errorf("IPC max_frame must be in [2, %d] bytes", AbsoluteMaxFrame)
	}
	if frame.Flags&^flagCompressed != 0 {
		return nil, fmt.Errorf("IPC frame uses reserved flag bits")
	}
	if !knownMessageType(uint8(frame.Type)) {
		return nil, fmt.Errorf("IPC frame uses an unknown message type")
	}
	if len(frame.Payload) > maxFrame-2 {
		return nil, fmt.Errorf("IPC payload exceeds max_frame")
	}
	length := len(frame.Payload) + 2
	encoded := make([]byte, length+4)
	binary.BigEndian.PutUint32(encoded, uint32(length))
	encoded[4] = frame.Flags
	encoded[5] = byte(frame.Type)
	copy(encoded[6:], frame.Payload)
	return encoded, nil
}

// DecodeBatch is the result of feeding bytes to a FrameDecoder.
type DecodeBatch struct {
	Frames []Frame
	Errors []DecodeError
}

// FrameDecoder is the streaming Schema 4.1 frame decoder. It accepts
// arbitrary chunking of the byte stream and mirrors IpcFrameDecoder,
// including its fatal semantics: an undersize or oversize declared length
// is unrecoverable and latches the decoder.
type FrameDecoder struct {
	maxFrame       int
	header         [4]byte
	headerUsed     int
	declaredLength int
	body           []byte
	bodyUsed       int
	fatal          bool
	counters       DecoderCounters
}

// NewFrameDecoder builds a decoder with the given per-frame byte ceiling
// (flags+type+payload).
func NewFrameDecoder(maxFrame int) (*FrameDecoder, error) {
	if maxFrame < 2 || maxFrame > AbsoluteMaxFrame {
		return nil, fmt.Errorf("IPC max_frame must be in [2, %d] bytes", AbsoluteMaxFrame)
	}
	return &FrameDecoder{maxFrame: maxFrame}, nil
}

// Fatal reports whether the decoder has latched an unrecoverable error.
func (d *FrameDecoder) Fatal() bool { return d.fatal }

// BufferedBytes reports bytes held for an incomplete frame.
func (d *FrameDecoder) BufferedBytes() int { return d.headerUsed + d.bodyUsed }

// Counters returns a snapshot of the decoder counters.
func (d *FrameDecoder) Counters() DecoderCounters { return d.counters }

// Feed consumes stream bytes and returns every frame and error completed
// by them.
func (d *FrameDecoder) Feed(data []byte) DecodeBatch {
	var batch DecodeBatch
	if d.fatal || len(data) == 0 {
		return batch
	}
	d.counters.BytesReceived += uint64(len(data))
	offset := 0
	for offset < len(data) && !d.fatal {
		if d.headerUsed < len(d.header) {
			amount := min(len(d.header)-d.headerUsed, len(data)-offset)
			copy(d.header[d.headerUsed:], data[offset:offset+amount])
			d.headerUsed += amount
			offset += amount
			if d.headerUsed < len(d.header) {
				continue
			}
			d.declaredLength = int(binary.BigEndian.Uint32(d.header[:]))
			if d.declaredLength < 2 {
				d.counters.Malformed++
				d.fatal = true
				batch.Errors = append(batch.Errors, DecodeError{ErrInvalidLength, true})
				continue
			}
			if d.declaredLength > d.maxFrame {
				d.counters.Malformed++
				d.counters.Oversize++
				d.fatal = true
				batch.Errors = append(batch.Errors, DecodeError{ErrOversizeFrame, true})
				continue
			}
			d.body = make([]byte, d.declaredLength)
			d.bodyUsed = 0
		}
		amount := min(d.declaredLength-d.bodyUsed, len(data)-offset)
		copy(d.body[d.bodyUsed:], data[offset:offset+amount])
		d.bodyUsed += amount
		offset += amount
		if d.bodyUsed == d.declaredLength {
			d.finishFrame(&batch)
			d.headerUsed = 0
			d.declaredLength = 0
			d.body = nil
			d.bodyUsed = 0
		}
	}
	return batch
}

func (d *FrameDecoder) finishFrame(batch *DecodeBatch) {
	flags := d.body[0]
	if flags&^flagCompressed != 0 {
		d.counters.Malformed++
		d.counters.ReservedFlags++
		batch.Errors = append(batch.Errors, DecodeError{ErrReservedFlags, false})
		return
	}
	if !knownMessageType(d.body[1]) {
		d.counters.Malformed++
		d.counters.UnknownTypes++
		batch.Errors = append(batch.Errors, DecodeError{ErrUnknownType, false})
		return
	}
	payload := make([]byte, len(d.body)-2)
	copy(payload, d.body[2:])
	batch.Frames = append(batch.Frames, Frame{flags, MessageType(d.body[1]), payload})
	d.counters.FramesDecoded++
}

func min(a, b int) int {
	if a < b {
		return a
	}
	return b
}
