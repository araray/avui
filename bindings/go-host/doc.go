// Package host is the pure-Go client for the out-of-process avui-host
// protocol (spec file 11 §12.3.3; AVUI-ABI-012 pure-Go portion,
// AVUI-ABI-015/016, AVUI-RUN-024, AVUI-CTL-011).
//
// The package speaks exactly the frozen H1 wire protocol: the Schema 4.1
// framed envelope (4-byte big-endian length covering flags+type+payload, one
// flags byte, one message-type byte, payload), the avui.ipc.hello/v1 /
// avui.ipc.welcome/v1 version and capability negotiation, the framed
// avui.ipc.ping/v1 / avui.ipc.pong/v1 heartbeat, and avui.control/v1
// operation envelopes carried verbatim in HOST_OP frames. It adds no
// parallel or undocumented protocol variant. Byte parity with the C++
// reference implementation (cpp/src/runtime/ipc.cpp,
// cpp/src/host/protocol.cpp) is proven against the generated corpus in
// testdata/corpus (regenerate with scripts/gen-corpus.sh).
//
// The module is pure Go: no cgo and no C/C++ headers at build or run time.
// The C++ appears only in test tooling (the corpus generator and the
// loopback host child), never in the shipped package.
//
// # Usage
//
// Spawn a host child and submit control operations:
//
//	proc, err := host.Spawn(host.ProcessConfig{Argv: []string{"avui-host"}})
//	if err != nil { ... }
//	client := host.NewClient(host.ClientConfig{ClientID: "my-app"}, proc)
//	if err := client.Start(ctx); err != nil { ... }
//	op, err := client.Submit(ctx, host.Envelope{
//	    ID: "op-1", Method: "inspect",
//	    Target: "avui://app/demo", TraceID: "trace-1",
//	})
//	outcome := <-op.C // terminal outcomes close the channel
//
// # Failure isolation
//
// A crashed, killed, hung, or protocol-violating host produces the
// deterministic host.lost fan-out: every outstanding and every subsequent
// operation completes with the structured io/host.lost error, and the
// session is terminal — reconnect is not normative and never attempted.
// The child process is always reaped; no zombies survive Close.
package host
