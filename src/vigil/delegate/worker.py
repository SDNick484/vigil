"""The worker's process, and the lines of JSON that go to it and come from it. This is the one place
that starts a worker, with a command line that `vigil.delegate.sandbox.worker_command` made."""

import contextlib
import json
import os
import queue
import signal
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import IO, Any

MAX_LINE = 2**24
"""The longest message, in bytes, that is read. A longer one ends the run."""
MAX_LOG = 2**23
"""How many bytes of the conversation the log keeps."""
_WAITING = 256
"""How many messages may wait, each way. A worker that sends more has to wait, and one that leaves
more unread is taken to be gone."""
GRACE = 2.0
"""Seconds a worker has to end by itself, once its input is closed."""


class WorkerGone(Exception):
    """The worker ended, or sent something that cannot be a message."""


class Worker:
    """A started worker. It writes `log.jsonl` and `stderr.txt` in `folder`."""

    def __init__(self, argv: Sequence[str], folder: Path) -> None:
        self._log = _create(folder / "log.jsonl")
        self._logged = 0
        self._received: queue.Queue[bytes | None] = queue.Queue(_WAITING)
        self._outgoing: queue.Queue[bytes | None] = queue.Queue(_WAITING)
        try:
            with _create(folder / "stderr.txt") as errors:
                self._process = subprocess.Popen(  # noqa: S603 - built by the sandbox, no shell
                    argv,
                    cwd="/",
                    env={},
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=errors,
                    # A process group of its own, to be ended as one.
                    start_new_session=True,
                )
        except BaseException:
            self._log.close()
            raise
        assert self._process.stdin is not None and self._process.stdout is not None
        self._stdin, self._stdout = self._process.stdin, self._process.stdout
        # A worker that does not read, or writes without end, must not stop the runner's clock.
        self._threads = [
            threading.Thread(target=self._read, daemon=True),
            threading.Thread(target=self._write, daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    @property
    def pid(self) -> int:
        return self._process.pid

    def send(self, message: Mapping[str, object]) -> None:
        line = json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n"
        self._note("to", line)
        try:
            self._outgoing.put_nowait(line)
        except queue.Full:
            raise WorkerGone from None

    def receive(self, timeout: float) -> dict[str, Any] | None:
        """The next message, or None when none came in time or the line was not a JSON object.
        Raises `WorkerGone`."""
        try:
            line = self._received.get(timeout=timeout)
        except queue.Empty:
            return None
        if line is None:
            raise WorkerGone
        self._note("from", line)
        try:
            message = json.loads(line)
        except ValueError, RecursionError:
            return None
        return message if isinstance(message, dict) else None

    def stop(self) -> None:
        """End the worker and everything in its process group."""
        with contextlib.suppress(queue.Full):
            self._outgoing.put_nowait(None)
        self._ended_within(GRACE)
        # The leader is not waited for yet, so its id cannot have gone to another group.
        self._signal(signal.SIGTERM)
        self._ended_within(GRACE)
        self._signal(signal.SIGKILL)
        self._process.wait()
        deadline = time.monotonic() + GRACE
        for thread in self._threads:
            while thread.is_alive() and time.monotonic() < deadline:
                with contextlib.suppress(queue.Empty):
                    self._received.get_nowait()
                thread.join(0.01)
        if not any(thread.is_alive() for thread in self._threads):
            self._stdout.close()
        self._log.close()

    def _ended_within(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        look = os.WEXITED | os.WNOHANG | os.WNOWAIT
        while os.waitid(os.P_PID, self.pid, look) is None and time.monotonic() < deadline:
            time.sleep(0.02)

    def _signal(self, number: signal.Signals) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.pid, number)

    def _read(self) -> None:
        while line := self._stdout.readline(MAX_LINE + 1):
            if len(line) > MAX_LINE:
                break
            self._received.put(line)
        self._received.put(None)

    def _write(self) -> None:
        with contextlib.suppress(OSError):
            while (line := self._outgoing.get()) is not None:
                self._stdin.write(line)
                self._stdin.flush()
        with contextlib.suppress(OSError):
            self._stdin.close()

    def _note(self, way: str, line: bytes) -> None:
        text = json.dumps({"at": time.time(), way: line.decode("utf-8", "replace")}) + "\n"
        self._logged += len(text)
        if self._logged <= MAX_LOG:
            with contextlib.suppress(OSError):
                self._log.write(text.encode())


def _create(path: Path) -> IO[bytes]:
    return open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600), "wb")
