package host

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"sync"
	"syscall"
)

// Process ownership for the host child (AVUI-RUN-024, AVUI-ABI-016): the
// embedding side spawns avui-host with an anonymous framed channel — a
// socketpair on fd 3 — its own process group for process-tree ownership,
// and a dedicated waiter that always reaps the child (no zombies). The
// channel is a socket, never a terminal handle.
//
// Launch environment of the child (process.hpp): AVUI_HOST_CHANNEL=fd,
// AVUI_HOST_IPC_FD=3, AVUI_HOST_PARENT_PID, AVUI_HOST_PEER_ID.
const (
	// HostIPCFD is the descriptor number of the framed channel in the
	// child.
	HostIPCFD = 3
	// EnvChannelMode selects the framed channel placement.
	EnvChannelMode = "AVUI_HOST_CHANNEL"
	// EnvIPCFD names the channel descriptor in fd mode.
	EnvIPCFD = "AVUI_HOST_IPC_FD"
	// EnvParentPID lets the child arm its parent-death backstop.
	EnvParentPID = "AVUI_HOST_PARENT_PID"
	// EnvPeerID carries the negotiated client identity.
	EnvPeerID = "AVUI_HOST_PEER_ID"
)

// ProcessConfig is the child launch configuration (HostProcessConfig).
type ProcessConfig struct {
	// Argv[0] is the avui-host executable; required.
	Argv []string
	// Env adds child environment entries. The reserved AVUI_HOST_* fields
	// above are rejected.
	Env map[string]string
	// Dir is the child working directory (empty = inherit).
	Dir string
	// PeerID is passed as AVUI_HOST_PEER_ID (usually the client id).
	PeerID string
	// InheritStderr wires the child's stderr to the parent's; by default
	// the child's stderr is discarded.
	InheritStderr bool
}

var reservedEnv = []string{EnvChannelMode, EnvIPCFD, EnvParentPID, EnvPeerID}

// Process is the spawned host child and its framed transport.
type Process struct {
	cmd    *exec.Cmd
	socket *os.File

	waitOnce sync.Once
	waitErr  error
	waitCh   chan error

	killOnce sync.Once
}

// Spawn launches the host child: a socketpair becomes the framed channel on
// the child's fd 3, the child gets its own process group, and a waiter
// goroutine reaps it from the start — a Process never leaves a zombie.
func Spawn(config ProcessConfig) (*Process, error) {
	if len(config.Argv) == 0 || config.Argv[0] == "" {
		return nil, errors.New("host process argv is empty")
	}
	for _, key := range reservedEnv {
		if _, ok := config.Env[key]; ok {
			return nil, fmt.Errorf("host environment overrides a reserved AVUI process field: %s", key)
		}
	}
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM, 0)
	if err != nil {
		return nil, fmt.Errorf("host channel socketpair creation failed: %w", err)
	}
	parentFD, childFD := fds[0], fds[1]
	parentSocket := os.NewFile(uintptr(parentFD), "avui-host-channel")
	childSocket := os.NewFile(uintptr(childFD), "avui-host-channel-child")
	if parentSocket == nil || childSocket == nil {
		return nil, errors.New("host channel socketpair creation failed")
	}

	cmd := exec.Command(config.Argv[0], config.Argv[1:]...)
	cmd.Dir = config.Dir
	cmd.Env = os.Environ()
	for key, value := range config.Env {
		cmd.Env = append(cmd.Env, key+"="+value)
	}
	cmd.Env = append(cmd.Env,
		EnvChannelMode+"=fd",
		fmt.Sprintf("%s=%d", EnvIPCFD, HostIPCFD),
		fmt.Sprintf("%s=%d", EnvParentPID, os.Getpid()),
		EnvPeerID+"="+config.PeerID,
	)
	// ExtraFiles land on fd 3, 4, ... in the child: the channel is fd 3.
	cmd.ExtraFiles = []*os.File{childSocket}
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if config.InheritStderr {
		cmd.Stderr = os.Stderr
	}
	if err := cmd.Start(); err != nil {
		parentSocket.Close()
		childSocket.Close()
		return nil, fmt.Errorf("host spawn failed: %w", err)
	}
	// The parent's copy of the child end is closed immediately; the channel
	// is strictly the two surviving endpoints.
	childSocket.Close()

	process := &Process{cmd: cmd, socket: parentSocket, waitCh: make(chan error, 1)}
	go func() { process.waitCh <- cmd.Wait() }()
	return process, nil
}

// PID is the child process id.
func (p *Process) PID() int { return p.cmd.Process.Pid }

// Read receives framed-channel bytes.
func (p *Process) Read(b []byte) (int, error) { return p.socket.Read(b) }

// Write sends framed-channel bytes.
func (p *Process) Write(b []byte) (int, error) { return p.socket.Write(b) }

// CloseChannel shuts the channel so the host observes EOF — the normative
// shutdown trigger (AVUI-ABI-016).
func (p *Process) CloseChannel() error { return p.socket.Close() }

// Terminate asks the child's process group to exit (SIGTERM).
func (p *Process) Terminate() error {
	return syscall.Kill(-p.cmd.Process.Pid, syscall.SIGTERM)
}

// Kill force-kills the child's process group (SIGKILL). The waiter reaps
// the child regardless; no zombie survives.
func (p *Process) Kill() error {
	var err error
	p.killOnce.Do(func() {
		if groupErr := syscall.Kill(-p.cmd.Process.Pid, syscall.SIGKILL); groupErr != nil {
			err = groupErr
		}
		if killErr := p.cmd.Process.Kill(); killErr != nil && err == nil &&
			!errors.Is(killErr, os.ErrProcessDone) {
			err = killErr
		}
	})
	if errors.Is(err, syscall.ESRCH) {
		return nil
	}
	return err
}

// Wait blocks until the child is reaped and returns its exit status.
func (p *Process) Wait() error {
	p.waitOnce.Do(func() { p.waitErr = <-p.waitCh })
	return p.waitErr
}

// pidSelf is the embedding process id, carried in HELLO.
func pidSelf() int { return os.Getpid() }
