"""Run a subprocess with hard limits on both time and captured output."""

from __future__ import annotations

import subprocess
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from typing import IO

_CHUNK = 65_536


@dataclass(frozen=True, slots=True)
class Completed:
    exit_code: int | None  # None if the time limit was hit
    stdout: bytes
    stderr: bytes
    overflow: bool


class _Reader(threading.Thread):
    """Keeps the first `limit` bytes and drains the rest, so memory use stays bounded."""

    def __init__(self, stream: IO[bytes], limit: int) -> None:
        super().__init__(daemon=True)
        self._stream, self._limit = stream, limit
        self._kept = bytearray()
        self.overflow = threading.Event()

    def run(self) -> None:
        while chunk := self._stream.read1(_CHUNK):  # type: ignore[attr-defined]
            room = self._limit - len(self._kept)
            self._kept += chunk[:room]
            if len(chunk) > room:
                self.overflow.set()

    def data(self) -> bytes:
        return bytes(self._kept)


def run_limited(
    argv: Sequence[str],
    *,
    timeout: float,
    limit: int,
    stdin: bytes | None = None,
    merge_stderr: bool = False,
    stop_on_overflow: bool = False,
) -> Completed:
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
    )
    assert proc.stdout is not None
    out = _Reader(proc.stdout, limit)
    err = _Reader(proc.stderr, limit) if proc.stderr is not None else None
    readers = [r for r in (out, err) if r is not None]
    for reader in readers:
        reader.start()

    def feed() -> None:
        assert proc.stdin is not None
        try:
            proc.stdin.write(stdin or b"")
            proc.stdin.close()
        except BrokenPipeError:
            pass

    if stdin is not None:
        threading.Thread(target=feed, daemon=True).start()

    if stop_on_overflow:

        def guard() -> None:
            out.overflow.wait(timeout)
            if out.overflow.is_set():
                proc.kill()

        threading.Thread(target=guard, daemon=True).start()

    exit_code: int | None
    try:
        exit_code = proc.wait(timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        exit_code = None
    for reader in readers:
        reader.join(timeout=5)
    return Completed(
        exit_code, out.data(), err.data() if err else b"", any(r.overflow.is_set() for r in readers)
    )
