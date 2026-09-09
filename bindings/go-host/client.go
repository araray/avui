package host

import (
	"context"
	"errors"
	"fmt"
	"io"
	"sync"
	"time"
)

// Client is the embedding side of the out-of-process avui-host binding —
// the pure-Go counterpart of avui::host::HostClient (AVUI-ABI-015/016,
// AVUI-RUN-024). It performs the HELLO/WELCOME negotiation before any
// operation envelope is exchanged and then exchanges avui.control/v1
// envelopes in HOST_OP frames only.
//
// Failure isolation is the point of the mode: a crashed, killed, hung, or
// protocol-violating host produces the deterministic host.lost fan-out —
// every outstanding and every subsequent operation completes with the
// structured io/host.lost error — while the embedding process stays
// unaffected. host.lost is session-terminal; reconnect is not normative and
// this client never attempts it.
//
// Concurrency: all methods are safe to call from any goroutine. Inbound
// EVENT payloads and state transitions are delivered on the read goroutine;
// callbacks must not block. Operation outcomes are delivered on the
// operation's channel; terminal outcomes close it.

// ClientState mirrors HostClientState.
type ClientState uint8

const (
	StateCreated     ClientState = iota // constructed; Start not yet called
	StateHandshaking                    // HELLO sent; WELCOME pending
	StateReady                          // negotiated; operations admitted
	StateClosing                        // graceful close in progress (EOF sent, exit pending)
	StateLost                           // host.lost fan-out delivered; session-terminal
	StateClosed                         // orderly close completed
)

func (s ClientState) String() string {
	switch s {
	case StateCreated:
		return "created"
	case StateHandshaking:
		return "handshaking"
	case StateReady:
		return "ready"
	case StateClosing:
		return "closing"
	case StateLost:
		return "lost"
	case StateClosed:
		return "closed"
	}
	return "?"
}

// ClientConfig carries the bounds and identity of one host connection
// (HostClientConfig).
type ClientConfig struct {
	// ClientID is the framed peer identity (HELLO peer_id).
	ClientID string
	// Capabilities requests framed-envelope features and control-plane
	// grants ("grant:*", see GrantCapabilities). "codec:json" is always
	// offered.
	Capabilities []string

	HeartbeatPeriod      time.Duration // default 5s
	MissedHeartbeatLimit int           // default 2
	HandshakeTimeout     time.Duration // default 60s
	ShutdownGrace        time.Duration // default 3s
	MaxFrame             int           // default DefaultMaxFrame
	MaxEnvelopeBytes     int           // default DefaultMaxEnvelopeBytes
	MaxOutstandingOps    int           // default 64
}

func (c *ClientConfig) withDefaults() error {
	if c.ClientID == "" {
		c.ClientID = "host-client"
	}
	if len(c.ClientID) > maxTokenBytes {
		return errors.New("host client id is empty or out of domain")
	}
	if c.HeartbeatPeriod == 0 {
		c.HeartbeatPeriod = 5 * time.Second
	}
	if c.MissedHeartbeatLimit == 0 {
		c.MissedHeartbeatLimit = 2
	}
	if c.HandshakeTimeout == 0 {
		c.HandshakeTimeout = 60 * time.Second
	}
	if c.ShutdownGrace == 0 {
		c.ShutdownGrace = 3 * time.Second
	}
	if c.MaxFrame == 0 {
		c.MaxFrame = DefaultMaxFrame
	}
	if c.MaxEnvelopeBytes == 0 {
		c.MaxEnvelopeBytes = DefaultMaxEnvelopeBytes
	}
	if c.MaxOutstandingOps == 0 {
		c.MaxOutstandingOps = 64
	}
	if c.HeartbeatPeriod <= 0 || c.MissedHeartbeatLimit <= 0 {
		return errors.New("host heartbeat policy is out of domain")
	}
	if c.HandshakeTimeout <= 0 {
		return errors.New("host handshake timeout is out of domain")
	}
	if c.ShutdownGrace < 0 {
		return errors.New("host shutdown grace is out of domain")
	}
	if c.MaxOutstandingOps <= 0 {
		return errors.New("host outstanding bound is out of domain")
	}
	if _, err := NewFrameDecoder(c.MaxFrame); err != nil {
		return err
	}
	if c.MaxEnvelopeBytes <= 0 {
		return errors.New("host envelope bound is out of domain")
	}
	return nil
}

// Transport is the framed-channel seam (HostTransport in the reference).
// Process is the production implementation; tests may inject a scripted
// transport.
type Transport interface {
	io.Reader
	// Write sends bytes; short writes with a nil error are not allowed.
	Write(p []byte) (int, error)
	// CloseChannel shuts the channel so the peer observes EOF (the
	// normative host shutdown trigger) while inbound draining continues.
	CloseChannel() error
	// Terminate is the escalation after the shutdown grace elapses.
	Terminate() error
	// Kill is the final escalation.
	Kill() error
	// Wait reaps the transport; a waited transport leaves no zombie.
	Wait() error
	// PID is the child process id, or 0 for a non-process transport.
	PID() int
}

// ClientCounters mirror HostClientCounters.
type ClientCounters struct {
	OperationsSubmitted uint64
	OperationsCompleted uint64
	OperationsLost      uint64
	OperationsRejected  uint64
	MalformedFrames     uint64
	HeartbeatsSent      uint64
	HeartbeatsMissed    uint64
}

// Operation tracks one submitted HOST_OP envelope. Outcomes arrive on C;
// consent notifications and watch stream items are delivered without
// retiring the operation, and the terminal outcome closes C.
type Operation struct {
	ID      string
	TraceID string
	C       <-chan Outcome
}

// Admission errors.
var (
	// ErrNotReady: the client is not in the Ready state.
	ErrNotReady = errors.New("host client is not ready")
	// ErrAdmission: the bounded outstanding table is full or the operation
	// id is already outstanding.
	ErrAdmission = errors.New("host operation admission is saturated")
)

type pendingOp struct {
	traceID  string
	outcomes chan Outcome
	cancel   context.CancelFunc
}

// Client is one host-mode connection.
type Client struct {
	config    ClientConfig
	transport Transport

	mu           sync.Mutex
	state        ClientState
	welcome      *Welcome
	pending      map[string]*pendingOp
	nextNonce    uint64
	pendingNonce uint64
	missed       int
	lostReason   string
	counters     ClientCounters
	closeCh      chan struct{} // closed when the transport exits
	doneCh       chan struct{} // closed when the client is fully torn down

	handshakeDone chan error // buffered(1); read loop delivers once
	doneOnce      sync.Once

	// OnEvent receives inbound EVENT payloads (the versioned event
	// document). Invoked on the read goroutine; must not block.
	OnEvent func(payload map[string]any)
	// OnStateChange fires on every state transition; the Lost transition
	// carries the host.lost reason and follows the outstanding fan-out.
	OnStateChange func(state ClientState, reason string)

	writeMu sync.Mutex
	stopHB  chan struct{}
}

// NewClient builds a client over an already-spawned transport (see Spawn
// for the process implementation).
func NewClient(config ClientConfig, transport Transport) (*Client, error) {
	if transport == nil {
		return nil, errors.New("host client requires a transport")
	}
	if err := config.withDefaults(); err != nil {
		return nil, err
	}
	return &Client{
		config:    config,
		transport: transport,
		state:     StateCreated,
		pending:   map[string]*pendingOp{},
		nextNonce: 1,
	}, nil
}

// State returns the current client state.
func (c *Client) State() ClientState {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.state
}

// Welcome returns the negotiated parameters once Ready, nil before.
func (c *Client) Welcome() *Welcome {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.welcome
}

// OutstandingOperations reports the size of the outstanding table.
func (c *Client) OutstandingOperations() int {
	c.mu.Lock()
	defer c.mu.Unlock()
	return len(c.pending)
}

// Counters returns a snapshot of the client counters.
func (c *Client) Counters() ClientCounters {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.counters
}

// PID returns the host child process id (0 for non-process transports).
func (c *Client) PID() int { return c.transport.PID() }

// Start performs the HELLO/WELCOME negotiation, blocking until the host
// accepts, the handshake timeout (or ctx) elapses, or the channel fails.
// On success the client is Ready and the heartbeat is running.
func (c *Client) Start(ctx context.Context) error {
	c.mu.Lock()
	if c.state != StateCreated {
		c.mu.Unlock()
		return errors.New("host client Start requires the created state")
	}
	c.state = StateHandshaking
	c.handshakeDone = make(chan error, 1)
	c.closeCh = make(chan struct{})
	c.doneCh = make(chan struct{})
	c.stopHB = make(chan struct{})
	c.mu.Unlock()
	c.notifyState(StateHandshaking, "spawned")

	decoder, _ := NewFrameDecoder(c.config.MaxFrame)
	go c.readLoop(decoder)

	hello := Hello{
		Role:         RoleHostClient,
		PeerID:       c.config.ClientID,
		PID:          int64(pidSelf()),
		Protocol:     HostProtocolVersion,
		Capabilities: append([]string(nil), c.config.Capabilities...),
	}
	// The JSON payload codec is always offered so negotiation has a common
	// safe codec (AVUI-RUN-020).
	found := false
	for _, capability := range hello.Capabilities {
		if capability == "codec:json" {
			found = true
			break
		}
	}
	if !found {
		hello.Capabilities = append(hello.Capabilities, "codec:json")
	}
	payload, err := EncodeHello(hello)
	if err != nil {
		c.declareLost("host HELLO could not be encoded")
		return c.waitHandshake(ctx)
	}
	if !c.send(Frame{Type: TypeHello, Payload: payload}) {
		c.declareLost("host channel refused the HELLO frame")
		return c.waitHandshake(ctx)
	}
	return c.waitHandshake(ctx)
}

func (c *Client) waitHandshake(ctx context.Context) error {
	c.mu.Lock()
	done := c.handshakeDone
	c.mu.Unlock()
	timer := time.NewTimer(c.config.HandshakeTimeout)
	defer timer.Stop()
	select {
	case err := <-done:
		return err
	case <-timer.C:
		c.declareLost("host handshake timed out")
		return errors.New("host handshake timed out")
	case <-ctx.Done():
		c.declareLost("host handshake cancelled: " + ctx.Err().Error())
		return ctx.Err()
	}
}

// Submit sends one operation envelope in a HOST_OP frame. The returned
// Operation delivers every outcome (watch streams and consent-gated
// operations produce several) and closes its channel on the terminal
// outcome.
//
// After loss, submissions are accepted and completed with the structured
// io/host.lost error (AVUI-ABI-016). Before Ready, or when the bounded
// outstanding table is full, Submit fails with ErrNotReady/ErrAdmission and
// nothing is retained.
//
// ctx cancellation is local: the operation is unregistered and completes
// with an operation.cancelled outcome; the host is not signalled.
func (c *Client) Submit(ctx context.Context, envelope Envelope) (*Operation, error) {
	c.mu.Lock()
	if c.state == StateLost || c.lostReason != "" {
		c.counters.OperationsLost++
		lost := c.lostReason
		c.mu.Unlock()
		op := &Operation{ID: envelope.ID, TraceID: envelope.TraceID}
		ch := make(chan Outcome, 1)
		ch <- Outcome{ID: envelope.ID, TraceID: envelope.TraceID, Error: HostLostError(lost)}
		close(ch)
		op.C = ch
		return op, nil
	}
	if c.state != StateReady {
		c.counters.OperationsRejected++
		c.mu.Unlock()
		return nil, ErrNotReady
	}
	if len(c.pending) >= c.config.MaxOutstandingOps || c.pending[envelope.ID] != nil {
		c.counters.OperationsRejected++
		c.mu.Unlock()
		return nil, ErrAdmission
	}
	c.mu.Unlock()

	payload, err := EncodeHostOpRequest(envelope, c.config.MaxEnvelopeBytes)
	if err != nil {
		return nil, err
	}
	if !c.send(Frame{Type: TypeHostOp, Payload: payload}) {
		c.mu.Lock()
		c.counters.OperationsRejected++
		c.mu.Unlock()
		return nil, ErrAdmission
	}

	opCtx, cancel := context.WithCancel(ctx)
	entry := &pendingOp{traceID: envelope.TraceID, outcomes: make(chan Outcome, 4), cancel: cancel}
	c.mu.Lock()
	c.counters.OperationsSubmitted++
	c.pending[envelope.ID] = entry
	c.mu.Unlock()
	if opCtx.Done() != nil {
		go c.watchOperationContext(opCtx, envelope.ID, envelope.TraceID)
	}
	return &Operation{ID: envelope.ID, TraceID: envelope.TraceID, C: entry.outcomes}, nil
}

func (c *Client) watchOperationContext(ctx context.Context, id, traceID string) {
	<-ctx.Done()
	if ctx.Err() == context.Canceled {
		// An explicit Submit-context cancellation retires the operation
		// locally with the structured cancellation outcome.
		c.cancelOperation(id, traceID, &OperationError{
			Code:     "operation.cancelled",
			Category: "protocol",
			Message:  "operation context cancelled",
		})
		return
	}
	c.cancelOperation(id, traceID, &OperationError{
		Code:      "operation.timeout",
		Category:  "protocol",
		Retryable: true,
		Message:   "operation context deadline exceeded",
	})
}

func (c *Client) cancelOperation(id, traceID string, outcomeError *OperationError) {
	c.mu.Lock()
	entry, ok := c.pending[id]
	if ok {
		delete(c.pending, id)
		c.counters.OperationsLost++
	}
	c.mu.Unlock()
	if ok {
		entry.outcomes <- Outcome{ID: id, TraceID: entry.traceID, Error: outcomeError}
		close(entry.outcomes)
	}
}

// SendEvent sends a framed EVENT of the existing display/input protocol;
// the payload is the versioned event document ($schema required). False
// when not Ready.
func (c *Client) SendEvent(payload map[string]any) bool {
	c.mu.Lock()
	ready := c.state == StateReady
	c.mu.Unlock()
	if !ready {
		return false
	}
	encoded, err := EncodeIPCJSON(payload, c.config.MaxFrame-2)
	if err != nil {
		return false
	}
	return c.send(Frame{Type: TypeEvent, Payload: encoded})
}

// Close performs an orderly close: EOF to the host (the normative shutdown
// trigger, AVUI-ABI-016), then terminate/kill escalation at shutdown-grace
// intervals until the exit arrives. Idempotent; blocks until the transport
// is reaped.
func (c *Client) Close(reason string) {
	c.mu.Lock()
	switch c.state {
	case StateClosed, StateClosing:
		done := c.doneCh
		c.mu.Unlock()
		if done != nil {
			<-done
		}
		return
	case StateCreated:
		c.state = StateClosed
		c.mu.Unlock()
		c.notifyState(StateClosed, reason)
		c.finishDone()
		return
	case StateLost:
		transport := c.transport
		c.mu.Unlock()
		transport.Kill()
		transport.Wait()
		c.finishDone()
		return
	}
	c.state = StateClosing
	pending := c.pending
	c.pending = map[string]*pendingOp{}
	c.counters.OperationsLost += uint64(len(pending))
	c.mu.Unlock()
	c.notifyState(StateClosing, reason)

	// Undelivered operations of an orderly close complete as cancelled
	// loss: the host is gone from this client's perspective either way.
	for id, entry := range pending {
		entry.cancel()
		entry.outcomes <- Outcome{ID: id, TraceID: entry.traceID,
			Error: HostLostError("client closed the host connection")}
		close(entry.outcomes)
	}

	_ = c.transport.CloseChannel()
	timer := time.NewTimer(c.config.ShutdownGrace)
	select {
	case <-c.closeCh:
	case <-timer.C:
		_ = c.transport.Terminate()
		select {
		case <-c.closeCh:
		case <-time.After(c.config.ShutdownGrace):
			_ = c.transport.Kill()
			<-c.closeCh
		}
	}
	timer.Stop()
	_ = c.transport.Wait()

	c.mu.Lock()
	if c.state == StateClosing {
		c.state = StateClosed
	}
	c.mu.Unlock()
	c.notifyState(StateClosed, "host exited")
	c.finishDone()
}

// --- read loop and frame handling ---

func (c *Client) readLoop(decoder *FrameDecoder) {
	buffer := make([]byte, 64*1024)
	for {
		n, err := c.transport.Read(buffer)
		if n > 0 {
			batch := decoder.Feed(buffer[:n])
			// Completed frames are delivered before the errors the same
			// bytes produced: a peer's final valid frame still counts.
			for _, frame := range batch.Frames {
				c.handleFrame(frame)
			}
			for _, decodeError := range batch.Errors {
				c.handleDecodeError(decodeError)
			}
		}
		if err != nil {
			c.handleExit()
			return
		}
	}
}

func (c *Client) handleFrame(frame Frame) {
	c.mu.Lock()
	state := c.state
	c.mu.Unlock()

	if state == StateHandshaking {
		c.handleHandshakeFrame(frame)
		return
	}
	if state != StateReady {
		return
	}
	switch frame.Type {
	case TypeHostOp:
		c.handleHostOp(frame)
	case TypePing:
		nonce, err := DecodeHeartbeatNonce(frame)
		if err != nil {
			c.mu.Lock()
			c.counters.MalformedFrames++
			c.mu.Unlock()
			return
		}
		c.send(MakeHeartbeatFrame(TypePong, nonce, nowMillis()))
	case TypePong:
		c.handlePong(frame)
	case TypeEvent:
		payload, err := DecodeIPCJSON(frame.Payload)
		if err != nil {
			c.mu.Lock()
			c.counters.MalformedFrames++
			c.mu.Unlock()
			return
		}
		if c.OnEvent != nil {
			c.OnEvent(payload)
		}
	case TypeError:
		// The host counted a malformed frame of ours; the connection stays
		// usable. Nothing to answer.
		c.mu.Lock()
		c.counters.MalformedFrames++
		c.mu.Unlock()
	default:
		c.declareLost(fmt.Sprintf("protocol violation: unexpected frame type %d", byte(frame.Type)))
	}
}

func (c *Client) handleHandshakeFrame(frame Frame) {
	switch frame.Type {
	case TypeWelcome:
		welcome, err := DecodeWelcome(frame.Payload)
		if err != nil {
			c.declareLost("protocol violation: malformed WELCOME payload")
			return
		}
		if welcome.Protocol.Major != HostProtocolVersion.Major {
			c.declareLost("protocol violation: WELCOME accepted a foreign major")
			return
		}
		if welcome.Codec != "json" {
			// The client offers JSON only; a host negotiating anything else
			// cannot carry Schema 11.1 envelopes for this implementation.
			c.declareLost("protocol violation: WELCOME negotiated a foreign codec")
			return
		}
		c.mu.Lock()
		c.welcome = &welcome
		c.state = StateReady
		c.mu.Unlock()
		c.notifyState(StateReady, "negotiated")
		c.finishHandshake(nil)
		go c.heartbeatLoop()
	case TypeError:
		detail := "host rejected the handshake"
		if payload, err := DecodeIPCJSON(frame.Payload); err == nil {
			if message, ok := payload["message"].(string); ok {
				detail += ": " + message
			}
		}
		c.declareLost(detail)
	default:
		c.declareLost("protocol violation: expected WELCOME")
	}
}

func (c *Client) handleHostOp(frame Frame) {
	outcome, err := DecodeHostOpOutcome(frame.Payload, c.config.MaxEnvelopeBytes)
	if err != nil {
		c.mu.Lock()
		c.counters.MalformedFrames++
		c.mu.Unlock()
		return
	}
	c.mu.Lock()
	entry, ok := c.pending[outcome.ID]
	if !ok {
		c.counters.MalformedFrames++
		c.mu.Unlock()
		return
	}
	terminal := OutcomeIsTerminal(outcome)
	if terminal {
		delete(c.pending, outcome.ID)
		c.counters.OperationsCompleted++
	}
	c.mu.Unlock()
	entry.outcomes <- outcome
	if terminal {
		entry.cancel()
		close(entry.outcomes)
	}
}

func (c *Client) handlePong(frame Frame) {
	nonce, err := DecodeHeartbeatNonce(frame)
	if err != nil {
		c.mu.Lock()
		c.counters.MalformedFrames++
		c.mu.Unlock()
		return
	}
	c.mu.Lock()
	if c.pendingNonce == 0 {
		c.mu.Unlock()
		return
	}
	if nonce > c.pendingNonce {
		c.mu.Unlock()
		c.declareLost("protocol violation: PONG nonce mismatch")
		return
	}
	c.missed = 0
	if nonce == c.pendingNonce {
		c.pendingNonce = 0
	}
	c.mu.Unlock()
}

func (c *Client) handleDecodeError(decodeError DecodeError) {
	c.mu.Lock()
	c.counters.MalformedFrames++
	c.mu.Unlock()
	if decodeError.Fatal {
		c.declareLost("unrecoverable framing error: " + decodeError.Code.String())
		return
	}
	// Recoverable malformed frames are counted and answered with an ERROR
	// frame while the connection remains usable (AVUI-RUN-023).
	c.send(MakeErrorFrame(decodeError))
}

func (c *Client) handleExit() {
	c.mu.Lock()
	state := c.state
	if c.closeCh != nil {
		select {
		case <-c.closeCh:
		default:
			close(c.closeCh)
		}
	}
	c.mu.Unlock()
	switch state {
	case StateClosing, StateClosed, StateLost:
		return
	}
	c.declareLost("host channel closed")
}

func (c *Client) heartbeatLoop() {
	ticker := time.NewTicker(c.config.HeartbeatPeriod)
	defer ticker.Stop()
	for {
		select {
		case <-c.stopHB:
			return
		case <-ticker.C:
			if !c.heartbeatTick() {
				return
			}
		}
	}
}

func (c *Client) heartbeatTick() bool {
	c.mu.Lock()
	if c.state != StateReady {
		c.mu.Unlock()
		return false
	}
	if c.pendingNonce != 0 {
		c.missed++
		c.counters.HeartbeatsMissed++
		if c.missed >= c.config.MissedHeartbeatLimit {
			c.mu.Unlock()
			c.declareLost("host heartbeat lost")
			return false
		}
	}
	nonce := c.nextNonce
	c.nextNonce++
	c.pendingNonce = nonce
	c.counters.HeartbeatsSent++
	c.mu.Unlock()
	if !c.send(MakeHeartbeatFrame(TypePing, nonce, nowMillis())) {
		c.declareLost("host channel refused the heartbeat")
		return false
	}
	return true
}

// --- loss and teardown ---

func (c *Client) declareLost(reason string) {
	c.mu.Lock()
	if c.lostReason != "" {
		c.mu.Unlock()
		return
	}
	c.lostReason = reason
	pending := c.pending
	c.pending = map[string]*pendingOp{}
	c.counters.OperationsLost += uint64(len(pending))
	c.state = StateLost
	if c.stopHB != nil {
		close(c.stopHB)
	}
	c.mu.Unlock()

	// Fan-out precedes the state notification so observers see drained
	// pendings when the Lost transition is reported.
	for id, entry := range pending {
		entry.cancel()
		entry.outcomes <- Outcome{ID: id, TraceID: entry.traceID, Error: HostLostError(reason)}
		close(entry.outcomes)
	}
	c.notifyState(StateLost, reason)
	c.finishHandshake(errors.New(reason))
	_ = c.transport.Kill()
}

func (c *Client) finishHandshake(err error) {
	c.mu.Lock()
	done := c.handshakeDone
	c.handshakeDone = nil
	c.mu.Unlock()
	if done != nil {
		done <- err
	}
}

func (c *Client) notifyState(state ClientState, reason string) {
	if c.OnStateChange != nil {
		c.OnStateChange(state, reason)
	}
}

func (c *Client) send(frame Frame) bool {
	encoded, err := EncodeFrame(frame, c.config.MaxFrame)
	if err != nil {
		return false
	}
	c.writeMu.Lock()
	defer c.writeMu.Unlock()
	for len(encoded) > 0 {
		n, err := c.transport.Write(encoded)
		if err != nil {
			return false
		}
		encoded = encoded[n:]
	}
	return true
}

// finishDone closes doneCh exactly once, once the transport is reaped.
func (c *Client) finishDone() {
	c.doneOnce.Do(func() {
		if c.doneCh != nil {
			close(c.doneCh)
		}
	})
}
