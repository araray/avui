package host

import (
	"context"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// Loopback/session tests against the real C++ host child
// (cpp/tests/host/host_child_main.cpp) speaking the frozen H1 wire protocol.
// Build the child with scripts/build-host-child.sh or point AVUI_HOST_CHILD
// at a compatible binary; absent either, these tests skip.

func hostChildPath(t *testing.T) string {
	t.Helper()
	if override := os.Getenv("AVUI_HOST_CHILD"); override != "" {
		return override
	}
	candidate, err := filepath.Abs(filepath.Join("..", "..", "build-g2", "avui-host-child"))
	if err != nil {
		t.Fatal(err)
	}
	if info, err := os.Stat(candidate); err != nil || info.IsDir() {
		t.Skip("C++ host child not built; run bindings/go-host/scripts/build-host-child.sh")
	}
	return candidate
}

func spawnMode(t *testing.T, mode string) (*Client, *Process) {
	t.Helper()
	process, err := Spawn(ProcessConfig{
		Argv:   []string{hostChildPath(t), mode},
		PeerID: "go-loopback",
	})
	if err != nil {
		t.Fatalf("Spawn: %v", err)
	}
	client, err := NewClient(ClientConfig{
		ClientID:             "go-loopback",
		Capabilities:         []string{"grant:tree.read", "grant:state.read"},
		HeartbeatPeriod:      100 * time.Millisecond,
		MissedHeartbeatLimit: 3,
		HandshakeTimeout:     5 * time.Second,
		ShutdownGrace:        500 * time.Millisecond,
	}, process)
	if err != nil {
		t.Fatal(err)
	}
	return client, process
}

func TestLoopbackSession(t *testing.T) {
	client, process := spawnMode(t, "serve")
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := client.Start(ctx); err != nil {
		t.Fatalf("Start: %v", err)
	}
	welcome := client.Welcome()
	if welcome == nil || welcome.RunID != "child-run" || welcome.Codec != "json" {
		t.Fatalf("welcome: %+v", welcome)
	}

	// A real control-plane round trip: inspect the demo application.
	op, err := client.Submit(ctx, Envelope{
		ID: "loopback-1", Method: "inspect", Target: "avui://app/demo",
		TraceID: "trace-loopback-1",
	})
	if err != nil {
		t.Fatalf("Submit: %v", err)
	}
	select {
	case outcome := <-op.C:
		if outcome.Error != nil {
			t.Fatalf("inspect failed: %v", outcome.Error)
		}
		if outcome.Result == nil {
			t.Fatalf("inspect returned no result: %+v", outcome)
		}
	case <-ctx.Done():
		t.Fatal("inspect timed out")
	}
	if client.OutstandingOperations() != 0 {
		t.Fatal("the operation must be retired")
	}

	// Orderly close: EOF is the host's normative shutdown trigger; the
	// child exits 0 and is reaped.
	client.Close("test done")
	if err := process.Wait(); err != nil {
		t.Fatalf("the cooperative host must exit 0: %v", err)
	}
	if client.State() != StateClosed {
		t.Fatalf("state: %s", client.State())
	}
}

func TestLoopbackCrashOnOp(t *testing.T) {
	client, process := spawnMode(t, "crash-on-op")
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := client.Start(ctx); err != nil {
		t.Fatalf("Start: %v", err)
	}
	op, err := client.Submit(ctx, Envelope{
		ID: "doomed", Method: "inspect", Target: "avui://app/demo", TraceID: "trace-doomed",
	})
	if err != nil {
		t.Fatal(err)
	}
	select {
	case outcome := <-op.C:
		if !IsHostLost(outcome) {
			t.Fatalf("a crashed host must fan out host.lost: %+v", outcome)
		}
	case <-ctx.Done():
		t.Fatal("host.lost was not delivered")
	}
	if client.State() != StateLost {
		t.Fatalf("state: %s", client.State())
	}
	// The crashed child is always reaped.
	if err := process.Wait(); err == nil {
		t.Fatal("an aborted child must report a non-zero exit")
	}
	// Post-loss submissions complete with host.lost.
	after, err := client.Submit(ctx, Envelope{
		ID: "after", Method: "inspect", Target: "avui://app/demo", TraceID: "trace-after",
	})
	if err != nil {
		t.Fatal(err)
	}
	if outcome := <-after.C; !IsHostLost(outcome) {
		t.Fatalf("post-loss submit: %+v", outcome)
	}
}

func TestLoopbackCrashBeforeHandshake(t *testing.T) {
	client, process := spawnMode(t, "crash-now")
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := client.Start(ctx); err == nil {
		t.Fatal("a host that crashes before HELLO must fail the handshake")
	}
	if client.State() != StateLost {
		t.Fatalf("state: %s", client.State())
	}
	if err := process.Wait(); err == nil {
		t.Fatal("an aborted child must report a non-zero exit")
	}
}

func TestLoopbackHungHost(t *testing.T) {
	client, process := spawnMode(t, "hang")
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := client.Start(ctx); err != nil {
		t.Fatalf("Start: %v", err)
	}
	deadline := time.Now().Add(5 * time.Second)
	for client.State() != StateLost && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if client.State() != StateLost {
		t.Fatal("a hung host must trip the heartbeat watchdog")
	}
	_ = process.Kill()
	_ = process.Wait()
}

func TestLoopbackProtocolViolation(t *testing.T) {
	client, process := spawnMode(t, "violate")
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := client.Start(ctx); err != nil {
		t.Fatalf("Start: %v", err)
	}
	deadline := time.Now().Add(5 * time.Second)
	for client.State() != StateLost && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if client.State() != StateLost {
		t.Fatal("an oversize frame from the host must be fatal")
	}
	_ = process.Kill()
	_ = process.Wait()
}
