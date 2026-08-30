"""POSIX isolated-View process transport (AVUI-RUN-017/018/022/023)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import errno
from functools import partial
import os
import signal
import socket
import sys
import threading

from .ipc import (
    DEFAULT_MAX_FRAME,
    DEFAULT_QUEUE_CAPACITY,
    IpcDecodeBatch,
    IpcDeliveryQueue,
    IpcEnqueueResult,
    IpcFrame,
    IpcFrameDecoder,
    IpcQueuedFrame,
    encode_ipc_frame,
)
from .queue import Lane, Message, PostResult, RuntimeQueue
from .worker_supervisor import (
    ViewWorkerConfig,
    ViewWorkerExit,
    ViewWorkerSpawner,
    ViewWorkerSupervisorError,
    ViewWorkerTransport,
    ViewWorkerTransportCallbacks,
)


WORKER_IPC_FD_ENV = "AVUI_WORKER_IPC_FD"
WORKER_PARENT_PID_ENV = "AVUI_WORKER_PARENT_PID"
WORKER_VIEW_ID_ENV = "AVUI_WORKER_VIEW_ID"
WORKER_PEER_ID_ENV = "AVUI_WORKER_PEER_ID"
WORKER_CWD_ENV = "AVUI_WORKER_CWD"
WORKER_IPC_FD = 3
_READ_CHUNK_BYTES = 64 * 1024
_RESERVED_ENV = frozenset(
    {
        WORKER_IPC_FD_ENV,
        WORKER_PARENT_PID_ENV,
        WORKER_VIEW_ID_ENV,
        WORKER_PEER_ID_ENV,
        WORKER_CWD_ENV,
    }
)


class ViewWorkerProcessError(ViewWorkerSupervisorError):
    """A safe setup or I/O failure at the isolated process boundary."""


@dataclass(frozen=True, slots=True)
class ViewWorkerProcessOptions:
    max_frame: int = DEFAULT_MAX_FRAME
    outbound_capacity: int = DEFAULT_QUEUE_CAPACITY
    read_chunk_bytes: int = _READ_CHUNK_BYTES

    def __post_init__(self) -> None:
        # The concrete bounded primitives perform the authoritative validation.
        IpcFrameDecoder(self.max_frame)
        IpcDeliveryQueue(self.outbound_capacity, self.max_frame)
        if (
            type(self.read_chunk_bytes) is not int
            or not 1
            <= self.read_chunk_bytes
            <= min(DEFAULT_MAX_FRAME, self.max_frame)
        ):
            raise ViewWorkerProcessError("invalid worker read chunk bound")


class PosixViewWorkerTransport(ViewWorkerTransport):
    """One spawn-equivalent POSIX worker connected by a bounded socketpair."""

    def __init__(
        self,
        runtime_queue: RuntimeQueue,
        process_id: int,
        connection: socket.socket,
        callbacks: ViewWorkerTransportCallbacks,
        options: ViewWorkerProcessOptions,
    ) -> None:
        self._queue = runtime_queue
        self._pid = process_id
        self._connection = connection
        self._callbacks = callbacks
        self._decoder = IpcFrameDecoder(options.max_frame)
        self._outbound = IpcDeliveryQueue(
            options.outbound_capacity, options.max_frame
        )
        self._max_frame = options.max_frame
        self._read_chunk_bytes = options.read_chunk_bytes
        self._condition = threading.Condition()
        self._closing = False
        self._closed = False
        self._reader = threading.Thread(
            target=self._read_loop,
            name=f"avui-worker-read-{process_id}",
        )
        self._writer = threading.Thread(
            target=self._write_loop,
            name=f"avui-worker-write-{process_id}",
        )
        self._waiter = threading.Thread(
            target=self._wait_loop,
            name=f"avui-worker-wait-{process_id}",
        )
        started: list[threading.Thread] = []
        try:
            for thread in (self._reader, self._writer, self._waiter):
                thread.start()
                started.append(thread)
        except BaseException:
            self._begin_close()
            self._signal_process_group(signal.SIGKILL)
            for thread in started:
                thread.join()
            if self._waiter not in started:
                while True:
                    try:
                        os.waitpid(self._pid, 0)
                        break
                    except InterruptedError:
                        continue
                    except ChildProcessError:
                        break
            self._connection.close()
            self._closed = True
            raise

    @property
    def pid(self) -> int:
        return self._pid

    def send(self, frame: IpcFrame) -> IpcEnqueueResult:
        with self._condition:
            if self._closing:
                return IpcEnqueueResult.BACKPRESSURE
            result = self._outbound.enqueue(IpcQueuedFrame(frame))
            if result is not IpcEnqueueResult.BACKPRESSURE:
                self._condition.notify()
            return result

    def request_terminate(self) -> None:
        self._signal_process_group(signal.SIGTERM)

    def force_kill(self) -> None:
        self._begin_close()
        self._signal_process_group(signal.SIGKILL)

    def _signal_process_group(self, selected_signal: int) -> None:
        try:
            os.killpg(self._pid, selected_signal)
        except ProcessLookupError:
            return
        except OSError:
            try:
                os.kill(self._pid, selected_signal)
            except OSError:
                pass

    def _begin_close(self) -> None:
        with self._condition:
            if self._closing:
                return
            self._closing = True
            self._condition.notify_all()
        try:
            self._connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _post(self, message: Message) -> bool:
        result = self._queue.post(message)
        if result in {PostResult.ACCEPTED, PostResult.COALESCED}:
            return True
        self.force_kill()
        return False

    def _post_frame(self, frame: IpcFrame) -> bool:
        return self._post(
            Message(
                Lane.PROVIDER,
                lambda: self._callbacks.on_frame(frame),
            )
        )

    def _post_decode_batch(self, batch: IpcDecodeBatch) -> bool:
        for error in batch.errors:
            if not self._post(
                Message(
                    Lane.PROVIDER,
                    partial(self._callbacks.on_decode_error, error),
                )
            ):
                return False
        for frame in batch.frames:
            if not self._post_frame(frame):
                return False
        return True

    def _read_loop(self) -> None:
        try:
            while True:
                with self._condition:
                    if self._closing:
                        return
                try:
                    chunk = self._connection.recv(self._read_chunk_bytes)
                except InterruptedError:
                    continue
                except OSError:
                    with self._condition:
                        closing = self._closing
                    if not closing:
                        self.force_kill()
                    return
                if not chunk:
                    self.force_kill()
                    return
                batch = self._decoder.feed(chunk)
                if not self._post_decode_batch(batch) or self._decoder.fatal:
                    return
        except BaseException:
            self.force_kill()

    def _write_loop(self) -> None:
        try:
            while True:
                with self._condition:
                    while not self._closing and self._outbound.size == 0:
                        self._condition.wait()
                    if self._closing:
                        return
                    queued = self._outbound.take()
                if queued is None:
                    continue
                encoded = encode_ipc_frame(
                    queued.frame, max_frame=self._max_frame
                )
                try:
                    self._connection.sendall(encoded)
                except OSError:
                    self.force_kill()
                    return
        except BaseException:
            self.force_kill()

    def _wait_loop(self) -> None:
        status = 0
        while True:
            try:
                waited, status = os.waitpid(self._pid, 0)
            except InterruptedError:
                continue
            except ChildProcessError:
                waited = self._pid
                status = 0
            break
        self._begin_close()
        exit_code = -1
        term_signal = 0
        if waited == self._pid:
            if os.WIFEXITED(status):
                exit_code = os.WEXITSTATUS(status)
            elif os.WIFSIGNALED(status):
                term_signal = os.WTERMSIG(status)
        callback = self._callbacks.on_exit
        self._post(
            Message(
                Lane.LIFECYCLE,
                lambda: callback(ViewWorkerExit(exit_code, term_signal)),
                coalesce_key=f"worker-exit:{self._pid}",
                emergency=True,
            )
        )

    def close(self) -> None:
        with self._condition:
            if self._closed:
                return
        self.force_kill()
        current = threading.current_thread()
        for thread in (self._reader, self._writer, self._waiter):
            if thread is not current:
                thread.join()
        try:
            self._connection.close()
        except OSError:
            pass
        with self._condition:
            self._closed = True


def _worker_environment(config: ViewWorkerConfig) -> dict[str, str]:
    if any(name in _RESERVED_ENV for name in config.env):
        raise ViewWorkerProcessError(
            "worker environment overrides a reserved AVUI process field"
        )
    environment = dict(os.environ)
    environment.update(config.env)
    environment.update(
        {
            WORKER_IPC_FD_ENV: str(WORKER_IPC_FD),
            WORKER_PARENT_PID_ENV: str(os.getpid()),
            WORKER_VIEW_ID_ENV: config.view_id,
            WORKER_PEER_ID_ENV: config.peer_id,
            WORKER_CWD_ENV: config.cwd,
        }
    )
    return environment


def _spawn_posix_worker(
    runtime_queue: RuntimeQueue,
    config: ViewWorkerConfig,
    callbacks: ViewWorkerTransportCallbacks,
    options: ViewWorkerProcessOptions,
) -> PosixViewWorkerTransport:
    if os.name != "posix" or not hasattr(os, "posix_spawnp"):
        raise ViewWorkerProcessError(
            "POSIX View worker transport is unavailable on this platform"
        )
    environment = _worker_environment(config)
    parent_socket, child_socket = socket.socketpair(
        socket.AF_UNIX, socket.SOCK_STREAM
    )
    child_fd = child_socket.fileno()
    os.set_inheritable(child_fd, True)
    closefrom = getattr(os, "POSIX_SPAWN_CLOSEFROM", None)
    file_actions: list[tuple[object, ...]] = [
        (os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0o600),
        (os.POSIX_SPAWN_OPEN, 1, os.devnull, os.O_WRONLY, 0o600),
        (os.POSIX_SPAWN_OPEN, 2, os.devnull, os.O_WRONLY, 0o600),
        (os.POSIX_SPAWN_DUP2, child_fd, WORKER_IPC_FD),
    ]
    if closefrom is not None:
        file_actions.append((closefrom, WORKER_IPC_FD + 1))
    else:  # pragma: no cover - Python before POSIX_SPAWN_CLOSEFROM
        descriptor_directory = next(
            (
                path
                for path in ("/proc/self/fd", "/dev/fd")
                if os.path.isdir(path)
            ),
            None,
        )
        if descriptor_directory is None:
            parent_socket.close()
            child_socket.close()
            raise ViewWorkerProcessError(
                "cannot enumerate descriptors for isolated worker spawn"
            )
        descriptors = sorted(
            int(name)
            for name in os.listdir(descriptor_directory)
            if name.isdecimal()
            and int(name) > WORKER_IPC_FD
            and int(name) != child_fd
        )
        file_actions.extend(
            (os.POSIX_SPAWN_CLOSE, descriptor)
            for descriptor in descriptors
        )
        if child_fd != WORKER_IPC_FD:
            file_actions.append((os.POSIX_SPAWN_CLOSE, child_fd))
    launcher_argv = (
        sys.executable,
        "-m",
        "avui.runtime._worker_launcher",
        *config.argv,
    )
    try:
        process_id = os.posix_spawnp(
            sys.executable,
            launcher_argv,
            environment,
            file_actions=file_actions,
            setpgroup=0,
        )
    except (OSError, ValueError) as error:
        parent_socket.close()
        child_socket.close()
        raise ViewWorkerProcessError("worker spawn failed") from error
    child_socket.close()
    return PosixViewWorkerTransport(
        runtime_queue, process_id, parent_socket, callbacks, options
    )


def make_posix_view_worker_spawner(
    runtime_queue: RuntimeQueue,
    options: ViewWorkerProcessOptions | None = None,
) -> ViewWorkerSpawner:
    """Create a supervisor spawner whose callbacks enter the runtime queue."""

    if not isinstance(runtime_queue, RuntimeQueue):
        raise TypeError("worker process spawner requires a RuntimeQueue")
    selected = options or ViewWorkerProcessOptions()
    if not isinstance(selected, ViewWorkerProcessOptions):
        raise TypeError("invalid worker process options")

    def spawn(
        config: ViewWorkerConfig, callbacks: ViewWorkerTransportCallbacks
    ) -> ViewWorkerTransport:
        return _spawn_posix_worker(
            runtime_queue, config, callbacks, selected
        )

    return spawn


class ViewWorkerChildConnection:
    """Worker-side blocking Schema 4.1 channel inherited from the launcher."""

    def __init__(
        self,
        connection: socket.socket,
        parent_pid: int,
        view_id: str,
        peer_id: str,
        max_frame: int,
    ) -> None:
        self._connection = connection
        self._parent_pid = parent_pid
        self._view_id = view_id
        self._peer_id = peer_id
        self._max_frame = max_frame
        self._decoder = IpcFrameDecoder(max_frame)
        self._send_lock = threading.Lock()
        self._closed = False

    @classmethod
    def from_environment(
        cls,
        environment: Mapping[str, str] | None = None,
        *,
        max_frame: int = DEFAULT_MAX_FRAME,
    ) -> ViewWorkerChildConnection:
        selected = os.environ if environment is None else environment
        try:
            descriptor = int(selected[WORKER_IPC_FD_ENV])
            parent_pid = int(selected[WORKER_PARENT_PID_ENV])
            view_id = selected[WORKER_VIEW_ID_ENV]
            peer_id = selected[WORKER_PEER_ID_ENV]
        except (KeyError, TypeError, ValueError) as error:
            raise ViewWorkerProcessError(
                "missing or invalid AVUI worker process environment"
            ) from error
        if (
            descriptor < 0
            or parent_pid <= 0
            or not view_id
            or not peer_id
            or os.isatty(descriptor)
        ):
            raise ViewWorkerProcessError("invalid AVUI worker process channel")
        try:
            connection = socket.socket(fileno=descriptor)
        except OSError as error:
            raise ViewWorkerProcessError(
                "AVUI worker process channel is unavailable"
            ) from error
        return cls(connection, parent_pid, view_id, peer_id, max_frame)

    @property
    def parent_pid(self) -> int:
        return self._parent_pid

    @property
    def view_id(self) -> str:
        return self._view_id

    @property
    def peer_id(self) -> str:
        return self._peer_id

    def send(self, frame: IpcFrame) -> None:
        encoded = encode_ipc_frame(frame, max_frame=self._max_frame)
        with self._send_lock:
            if self._closed:
                raise ViewWorkerProcessError("worker process channel is closed")
            try:
                self._connection.sendall(encoded)
            except OSError as error:
                raise ViewWorkerProcessError(
                    "worker process channel write failed"
                ) from error

    def receive(self) -> IpcDecodeBatch | None:
        while not self._closed:
            try:
                chunk = self._connection.recv(_READ_CHUNK_BYTES)
            except InterruptedError:
                continue
            except OSError as error:
                raise ViewWorkerProcessError(
                    "worker process channel read failed"
                ) from error
            if not chunk:
                self.close()
                return None
            batch = self._decoder.feed(chunk)
            if batch.frames or batch.errors:
                return batch
        return None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._connection.close()
        except OSError as error:
            if error.errno != errno.EBADF:
                raise

    def __enter__(self) -> ViewWorkerChildConnection:
        return self

    def __exit__(self, *_details: object) -> None:
        self.close()


__all__ = [
    "PosixViewWorkerTransport",
    "ViewWorkerChildConnection",
    "ViewWorkerProcessError",
    "ViewWorkerProcessOptions",
    "make_posix_view_worker_spawner",
]
