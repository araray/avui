package host

import (
	"context"
	"errors"
	"io"
	"os"
	"sync"
	"testing"
	"time"
)

// scriptedPipe is an in-memory Transport over two kernel-buffered pipes;
// the far end is driven by the test as a scripted host.
type scriptedPipe struct {
	in  *os.File // server -> client
	out *os.File // client -> server

	mu         sync.Mutex
	terminated bool
	killed     bool
}

// scriptConn is the server end of a scriptedPipe.
type scriptConn struct {
	in  *os.File // client -> server
	out *os.File // server -> client
}

func (c *scriptConn) Read(b []byte) (int, error)  { return c.in.Read(b) }
func (c *scriptConn) Write(b []byte) (int, error) { return c.out.Write(b) }
func (c *scriptConn) Close() error {
	c.in.Close()
	return c.out.Close()
}
func (c *scriptConn) SetReadDeadline(time.Time) error { return nil }

func newScriptedPipe(t *testing.T) (*scriptedPipe, *scriptConn) {
	t.Helper()
	c2sR, c2sW, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	s2cR, s2cW, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	return &scriptedPipe{in: s2cR, out: c2sW}, &scriptConn{in: c2sR, out: s2cW}
}

func (p *scriptedPipe) Read(b []byte) (int, error)  { return p.in.Read(b) }
func (p *scriptedPipe) Write(b []byte) (int, error) { return p.out.Write(b) }
func (p *scriptedPipe) CloseChannel() error         { return p.out.Close() }
func (p *scriptedPipe) Terminate() error {
	p.mu.Lock()
	p.terminated = true
	p.mu.Unlock()
	return nil
}
func (p *scriptedPipe) Kill() error {
	p.mu.Lock()
	p.killed = true
	p.mu.Unlock()
	p.out.Close()
	return p.in.Close()
}
func (p *scriptedPipe) Wait() error { return nil }
func (p *scriptedPipe) PID() int    { return 0 }

// readServerFrame reads exactly one frame from the server end.
func readServerFrame(t *testing.T, conn *scriptConn) Frame {
	t.Helper()
	decoder, _ := NewFrameDecoder(DefaultMaxFrame)
	buffer := make([]byte, 4096)
	for {
		n, err := conn.Read(buffer)
		if err != nil {
			t.Fatalf("server read: %v", err)
		}
		batch := decoder.Feed(buffer[:n])
		if len(batch.Errors) != 0 {
			t.Fatalf("server decode: %v", batch.Errors)
		}
		if len(batch.Frames) > 0 {
			return batch.Frames[0]
		}
	}
}

func writeServerFrame(t *testing.T, conn *scriptConn, frame Frame) {
	t.Helper()
	encoded, err := EncodeFrame(frame, DefaultMaxFrame)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := conn.Write(encoded); err != nil {
		t.Fatalf("server write: %v", err)
	}
}

// expectHello reads the client's HELLO and returns it.
func expectHello(t *testing.T, conn *scriptConn) Hello {
	t.Helper()
	frame := readServerFrame(t, conn)
	if frame.Type != TypeHello {
		t.Fatalf("expected HELLO, got %s", frame.Type)
	}
	payload, err := DecodeIPCJSON(frame.Payload)
	if err != nil {
		t.Fatalf("HELLO payload: %v", err)
	}
	if payload["$schema"] != "avui.ipc.hello/v1" || payload["role"] != RoleHostClient {
		t.Fatalf("HELLO identity: %v", payload)
	}
	pid, _ := requireIntField(payload, "pid")
	capabilities, _ := parseCapabilities(payload["capabilities"])
	return Hello{
		Role:         RoleHostClient,
		PeerID:       payload["peer_id"].(string),
		PID:          pid,
		Protocol:     HostProtocolVersion,
		Capabilities: capabilities,
	}
}

// readFrameE reads exactly one frame, returning errors instead of failing
// the test (safe from helper goroutines).
func readFrameE(conn *scriptConn) (Frame, error) {
	decoder, _ := NewFrameDecoder(DefaultMaxFrame)
	buffer := make([]byte, 4096)
	for {
		n, err := conn.Read(buffer)
		if err != nil {
			return Frame{}, err
		}
		batch := decoder.Feed(buffer[:n])
		if len(batch.Errors) != 0 {
			return Frame{}, errors.New("server decode error")
		}
		if len(batch.Frames) > 0 {
			return batch.Frames[0], nil
		}
	}
}

// answerWelcome responds to HELLO with a valid WELCOME.
func answerWelcome(t *testing.T, conn *scriptConn, hello Hello) {
	t.Helper()
	capabilities := []string{"codec:json"}
	for _, requested := range hello.Capabilities {
		if requested != "codec:json" {
			capabilities = append(capabilities, requested)
		}
	}
	payload, err := EncodeWelcome(Welcome{
		Protocol:     HostProtocolVersion,
		Codec:        "json",
		RunID:        "scripted-run",
		ThemeDigest:  "none",
		Capabilities: capabilities,
	})
	if err != nil {
		t.Fatal(err)
	}
	writeServerFrame(t, conn, Frame{Type: TypeWelcome, Payload: payload})
}

// startScripted runs the handshake on a scripted pipe and returns the
// client plus the server connection.
func startScripted(t *testing.T, config ClientConfig) (*Client, *scriptedPipe, *scriptConn) {
	t.Helper()
	transport, serverConn := newScriptedPipe(t)
	client, err := NewClient(config, transport)
	if err != nil {
		t.Fatal(err)
	}
	startErr := make(chan error, 1)
	go func() { startErr <- client.Start(context.Background()) }()
	hello := expectHello(t, serverConn)
	if hello.PID <= 0 {
		t.Fatalf("HELLO pid must be positive: %d", hello.PID)
	}
	answerWelcome(t, serverConn, hello)
	if err := <-startErr; err != nil {
		t.Fatalf("Start: %v", err)
	}
	if client.State() != StateReady {
		t.Fatalf("state: %s", client.State())
	}
	t.Cleanup(func() {
		client.Close("test cleanup")
		serverConn.Close()
	})
	return client, transport, serverConn
}

func fastConfig() ClientConfig {
	return ClientConfig{
		ClientID:             "go-test",
		Capabilities:         []string{"grant:tree.read"},
		HeartbeatPeriod:      50 * time.Millisecond,
		MissedHeartbeatLimit: 2,
		HandshakeTimeout:     2 * time.Second,
		ShutdownGrace:        50 * time.Millisecond,
	}
}

func TestHandshakeReady(t *testing.T) {
	client, _, _ := startScripted(t, fastConfig())
	welcome := client.Welcome()
	if welcome == nil || welcome.RunID != "scripted-run" || welcome.Codec != "json" {
		t.Fatalf("welcome: %+v", welcome)
	}
}

func TestHandshakeRejected(t *testing.T) {
	transport, serverConn := newScriptedPipe(t)
	defer serverConn.Close()
	client, err := NewClient(fastConfig(), transport)
	if err != nil {
		t.Fatal(err)
	}
	startErr := make(chan error, 1)
	go func() { startErr <- client.Start(context.Background()) }()
	expectHello(t, serverConn)
	writeServerFrame(t, serverConn, MakeErrorFrame(DecodeError{Code: ErrInvalidPayload, Fatal: true}))
	if err := <-startErr; err == nil {
		t.Fatal("a rejected handshake must fail Start")
	}
	if client.State() != StateLost {
		t.Fatalf("state: %s", client.State())
	}
}

func TestHandshakeTimeout(t *testing.T) {
	transport, serverConn := newScriptedPipe(t)
	defer serverConn.Close()
	config := fastConfig()
	config.HandshakeTimeout = 50 * time.Millisecond
	client, err := NewClient(config, transport)
	if err != nil {
		t.Fatal(err)
	}
	start := time.Now()
	// The scripted end reads the HELLO but never answers.
	go io.Copy(io.Discard, serverConn)
	if err := client.Start(context.Background()); err == nil {
		t.Fatal("a silent host must time out the handshake")
	}
	if time.Since(start) > 2*time.Second {
		t.Fatal("handshake timeout was not enforced")
	}
	if client.State() != StateLost {
		t.Fatalf("state: %s", client.State())
	}
}

func TestSubmitOutcome(t *testing.T) {
	client, _, serverConn := startScripted(t, fastConfig())
	op, err := client.Submit(context.Background(), Envelope{
		ID: "op-1", Method: "inspect", Target: "avui://app/demo", TraceID: "trace-1",
	})
	if err != nil {
		t.Fatal(err)
	}
	frame := readServerFrame(t, serverConn)
	if frame.Type != TypeHostOp {
		t.Fatalf("expected HOST_OP, got %s", frame.Type)
	}
	payload, err := ParseJSON(frame.Payload)
	if err != nil {
		t.Fatal(err)
	}
	document := payload.(map[string]any)
	if document["envelope"] != ControlEnvelopeSchema || document["method"] != "inspect" {
		t.Fatalf("envelope: %v", document)
	}
	outcomePayload, err := EncodeHostOpOutcome(Outcome{
		ID: "op-1", TraceID: "trace-1",
		Result: map[string]any{"kind": "app"},
	}, DefaultMaxEnvelopeBytes)
	if err != nil {
		t.Fatal(err)
	}
	writeServerFrame(t, serverConn, Frame{Type: TypeHostOp, Payload: outcomePayload})
	outcome, ok := <-op.C
	if !ok || !outcome.OK() || outcome.Result["kind"] != "app" {
		t.Fatalf("outcome: %+v ok=%v", outcome, ok)
	}
	if _, open := <-op.C; open {
		t.Fatal("a terminal outcome must close the channel")
	}
	if client.OutstandingOperations() != 0 {
		t.Fatal("a terminal outcome must retire the operation")
	}
}

func TestSubmitWatchStreamThenTerminal(t *testing.T) {
	client, _, serverConn := startScripted(t, fastConfig())
	op, err := client.Submit(context.Background(), Envelope{
		ID: "watch-1", Method: "watch", Target: "avui://app/demo/view/main",
		TraceID: "trace-w",
	})
	if err != nil {
		t.Fatal(err)
	}
	readServerFrame(t, serverConn)
	send := func(outcome Outcome) {
		payload, err := EncodeHostOpOutcome(outcome, DefaultMaxEnvelopeBytes)
		if err != nil {
			t.Fatal(err)
		}
		writeServerFrame(t, serverConn, Frame{Type: TypeHostOp, Payload: payload})
	}
	send(Outcome{ID: "watch-1", TraceID: "trace-w",
		Result: map[string]any{"subscriptionId": "sub-1", "revision": int64(1)}})
	item := <-op.C
	if !item.OK() || OutcomeIsTerminal(item) {
		t.Fatalf("watch item must be non-terminal: %+v", item)
	}
	if client.OutstandingOperations() != 1 {
		t.Fatal("a stream item must keep the operation outstanding")
	}
	send(Outcome{ID: "watch-1", TraceID: "trace-w",
		Error: &OperationError{Code: "operation.cancelled", Category: "protocol",
			Message: "watch ended"}})
	terminal := <-op.C
	if terminal.Error == nil || terminal.Error.Code != "operation.cancelled" {
		t.Fatalf("terminal: %+v", terminal)
	}
	if _, open := <-op.C; open {
		t.Fatal("terminal outcome must close the channel")
	}
}

func TestHostLostFanOut(t *testing.T) {
	client, _, serverConn := startScripted(t, fastConfig())
	op, err := client.Submit(context.Background(), Envelope{
		ID: "op-lost", Method: "inspect", Target: "avui://app/demo", TraceID: "t",
	})
	if err != nil {
		t.Fatal(err)
	}
	readServerFrame(t, serverConn)
	// The host dies: the channel closes mid-operation.
	serverConn.Close()
	outcome := <-op.C
	if !IsHostLost(outcome) {
		t.Fatalf("expected host.lost fan-out, got %+v", outcome)
	}
	if client.State() != StateLost {
		t.Fatalf("state: %s", client.State())
	}
	// Subsequent operations are accepted and completed with host.lost
	// (AVUI-ABI-016).
	after, err := client.Submit(context.Background(), Envelope{
		ID: "op-after", Method: "inspect", Target: "avui://app/demo", TraceID: "t2",
	})
	if err != nil {
		t.Fatal(err)
	}
	outcome = <-after.C
	if !IsHostLost(outcome) {
		t.Fatalf("post-loss submission must complete with host.lost: %+v", outcome)
	}
	counters := client.Counters()
	if counters.OperationsLost != 2 {
		t.Fatalf("operations lost: %d", counters.OperationsLost)
	}
}

func TestHeartbeatLost(t *testing.T) {
	transport, serverConn := newScriptedPipe(t)
	client, err := NewClient(fastConfig(), transport)
	if err != nil {
		t.Fatal(err)
	}
	lost := make(chan string, 1)
	// Callbacks must be installed before Start.
	client.OnStateChange = func(state ClientState, reason string) {
		if state == StateLost {
			lost <- reason
		}
	}
	startErr := make(chan error, 1)
	go func() { startErr <- client.Start(context.Background()) }()
	hello := expectHello(t, serverConn)
	answerWelcome(t, serverConn, hello)
	if err := <-startErr; err != nil {
		t.Fatalf("Start: %v", err)
	}
	t.Cleanup(func() {
		client.Close("test cleanup")
		serverConn.Close()
	})
	// Answer nothing: two missed periods trip the limit.
	go io.Copy(io.Discard, serverConn)
	select {
	case reason := <-lost:
		if reason != "host heartbeat lost" {
			t.Fatalf("reason: %q", reason)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the heartbeat watchdog never fired")
	}
}

func TestHeartbeatPongKeepsAlive(t *testing.T) {
	client, _, serverConn := startScripted(t, fastConfig())
	// Keep answering heartbeats until told to stop.
	stop := make(chan struct{})
	answered := make(chan int, 64)
	go func() {
		count := 0
		for {
			select {
			case <-stop:
				return
			default:
			}
			frame, err := readFrameE(serverConn)
			if err != nil {
				return
			}
			if frame.Type != TypePing {
				continue
			}
			nonce, err := DecodeHeartbeatNonce(frame)
			if err != nil {
				continue
			}
			encoded, err := EncodeFrame(MakeHeartbeatFrame(TypePong, nonce, nowMillis()), DefaultMaxFrame)
			if err != nil {
				return
			}
			if _, err := serverConn.Write(encoded); err != nil {
				return
			}
			count++
			answered <- count
		}
	}()
	// Five periods of responsive pongs: the session must stay ready.
	for i := 1; i <= 5; i++ {
		select {
		case <-answered:
		case <-time.After(5 * time.Second):
			t.Fatal("heartbeats stopped")
		}
	}
	if client.State() != StateReady {
		t.Fatalf("a responsive host must stay ready: %s", client.State())
	}
	if client.Counters().HeartbeatsSent < 5 {
		t.Fatalf("heartbeats sent: %+v", client.Counters())
	}
	close(stop)
}

func TestRecoverableMalformedFrameAnsweredWithError(t *testing.T) {
	client, _, serverConn := startScripted(t, fastConfig())
	// Reserved flag bits: a recoverable framing violation.
	if _, err := serverConn.Write([]byte{0, 0, 0, 2, 0x80, byte(TypePing)}); err != nil {
		t.Fatal(err)
	}
	frame := readServerFrame(t, serverConn)
	if frame.Type != TypeError {
		t.Fatalf("expected an ERROR frame answer, got %s", frame.Type)
	}
	payload, err := DecodeIPCJSON(frame.Payload)
	if err != nil {
		t.Fatal(err)
	}
	if payload["kind"] != "reserved-flags" || payload["fatal"] != false {
		t.Fatalf("error payload: %v", payload)
	}
	if client.State() != StateReady {
		t.Fatal("a recoverable framing error must not end the session")
	}
}

func TestFatalFrameEndsSession(t *testing.T) {
	client, _, serverConn := startScripted(t, fastConfig())
	if _, err := serverConn.Write([]byte{0x7f, 0xff, 0xff, 0xff}); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(5 * time.Second)
	for client.State() != StateLost && time.Now().Before(deadline) {
		time.Sleep(5 * time.Millisecond)
	}
	if client.State() != StateLost {
		t.Fatal("an oversize frame must be fatal")
	}
}

func TestUnexpectedFrameTypeEndsSession(t *testing.T) {
	client, _, serverConn := startScripted(t, fastConfig())
	writeServerFrame(t, serverConn, Frame{Type: TypeVMFull, Payload: []byte("{}")})
	deadline := time.Now().Add(5 * time.Second)
	for client.State() != StateLost && time.Now().Before(deadline) {
		time.Sleep(5 * time.Millisecond)
	}
	if client.State() != StateLost {
		t.Fatal("an unexpected frame type must end the session")
	}
}

func TestAdmissionBound(t *testing.T) {
	config := fastConfig()
	config.MaxOutstandingOps = 2
	client, _, serverConn := startScripted(t, config)
	go io.Copy(io.Discard, serverConn)
	envelope := func(id string) Envelope {
		return Envelope{ID: id, Method: "inspect", Target: "avui://app/demo", TraceID: "t-" + id}
	}
	if _, err := client.Submit(context.Background(), envelope("a")); err != nil {
		t.Fatal(err)
	}
	if _, err := client.Submit(context.Background(), envelope("b")); err != nil {
		t.Fatal(err)
	}
	if _, err := client.Submit(context.Background(), envelope("c")); !errors.Is(err, ErrAdmission) {
		t.Fatalf("a saturated table must reject: %v", err)
	}
	if _, err := client.Submit(context.Background(), envelope("a")); !errors.Is(err, ErrAdmission) {
		t.Fatalf("a duplicate id must reject: %v", err)
	}
}

func TestSubmitBeforeReady(t *testing.T) {
	transport, serverConn := newScriptedPipe(t)
	defer serverConn.Close()
	client, err := NewClient(fastConfig(), transport)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := client.Submit(context.Background(), Envelope{
		ID: "x", Method: "inspect", Target: "avui://app/demo", TraceID: "t",
	}); !errors.Is(err, ErrNotReady) {
		t.Fatalf("pre-ready submit: %v", err)
	}
}

func TestSubmitContextCancellation(t *testing.T) {
	client, _, serverConn := startScripted(t, fastConfig())
	go io.Copy(io.Discard, serverConn)
	ctx, cancel := context.WithCancel(context.Background())
	op, err := client.Submit(ctx, Envelope{
		ID: "cancel-me", Method: "watch", Target: "avui://app/demo/view/main", TraceID: "t",
	})
	if err != nil {
		t.Fatal(err)
	}
	cancel()
	select {
	case outcome := <-op.C:
		if outcome.Error == nil || outcome.Error.Code != "operation.cancelled" {
			t.Fatalf("cancelled outcome: %+v", outcome)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("cancellation was not delivered")
	}
	if client.OutstandingOperations() != 0 {
		t.Fatal("a cancelled operation must be unregistered")
	}
}

func TestOrderlyCloseCompletesPending(t *testing.T) {
	client, transport, serverConn := startScripted(t, fastConfig())
	op, err := client.Submit(context.Background(), Envelope{
		ID: "pending", Method: "inspect", Target: "avui://app/demo", TraceID: "t",
	})
	if err != nil {
		t.Fatal(err)
	}
	// The scripted host exits on EOF: drain until the channel closes, then
	// close the return path so the client observes the exit.
	go func() {
		io.Copy(io.Discard, serverConn)
		serverConn.Close()
	}()
	client.Close("test done")
	outcome := <-op.C
	if !IsHostLost(outcome) {
		t.Fatalf("pending operations must complete as lost on close: %+v", outcome)
	}
	if client.State() != StateClosed {
		t.Fatalf("state: %s", client.State())
	}
	transport.mu.Lock()
	killed := transport.killed
	transport.mu.Unlock()
	if killed {
		t.Fatal("a cooperative host must not be killed on an orderly close")
	}
	// Idempotent.
	client.Close("test done again")
}
