// Headless host-mode session: spawns avui-host as a child process, runs the
// HELLO/WELCOME negotiation, submits an inspect operation over HOST_OP, and
// shuts down with the normative EOF trigger. No terminal is touched.
//
// Usage:
//
//	go run ./examples/headless /path/to/avui-host
//
// For a self-contained demo, the C++ test child works as the host:
//
//	./scripts/build-host-child.sh
//	go run ./examples/headless ../../../build-g2/avui-host-child serve
package main

import (
	"context"
	"fmt"
	"os"
	"time"

	host "avui/bindings/go-host"
)

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: headless <avui-host executable> [args...]")
		os.Exit(2)
	}
	process, err := host.Spawn(host.ProcessConfig{
		Argv:   os.Args[1:],
		PeerID: "go-headless-example",
	})
	if err != nil {
		fmt.Fprintln(os.Stderr, "spawn:", err)
		os.Exit(1)
	}
	client, err := host.NewClient(host.ClientConfig{
		ClientID:     "go-headless-example",
		Capabilities: host.GrantCapabilities,
	}, process)
	if err != nil {
		fmt.Fprintln(os.Stderr, "client:", err)
		os.Exit(1)
	}
	client.OnStateChange = func(state host.ClientState, reason string) {
		fmt.Printf("state %s (%s)\n", state, reason)
	}

	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	if err := client.Start(ctx); err != nil {
		fmt.Fprintln(os.Stderr, "handshake:", err)
		os.Exit(1)
	}
	welcome := client.Welcome()
	fmt.Printf("negotiated protocol %s codec %s run %s capabilities %v\n",
		welcome.Protocol, welcome.Codec, welcome.RunID, welcome.Capabilities)

	op, err := client.Submit(ctx, host.Envelope{
		ID: "example-1", Method: "inspect", Target: "avui://app/demo",
		TraceID: "trace-example-1",
	})
	if err != nil {
		fmt.Fprintln(os.Stderr, "submit:", err)
		os.Exit(1)
	}
	for outcome := range op.C {
		switch {
		case outcome.Error != nil:
			fmt.Printf("inspect failed: %s/%s: %s\n",
				outcome.Error.Category, outcome.Error.Code, outcome.Error.Message)
		default:
			encoded, _ := host.MarshalJSON(outcome.Result)
			fmt.Printf("inspect result: %s\n", encoded)
		}
	}

	client.Close("example done")
	if err := process.Wait(); err != nil {
		fmt.Fprintln(os.Stderr, "host exit:", err)
		os.Exit(1)
	}
	fmt.Println("host exited cleanly")
}
