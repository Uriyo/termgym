from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from termgym.snapshot import Snapshot


class SandboxError(RuntimeError):
    """The infrastructure failed. Never a statement about how well the agent did."""


class WorkspaceTooLarge(Exception):
    """The agent left behind more data than the grader is willing to read."""


@dataclass(frozen=True, slots=True)
class ExecResult:
    output: str  # stdout and stderr, interleaved as a terminal would show them
    exit_code: int | None  # None if the command was killed at the time limit
    truncated: bool = False

    @property
    def timed_out(self) -> bool:
        return self.exit_code is None


class Sandbox(Protocol):
    def start(self, initial: Snapshot) -> None: ...

    def exec(self, command: str, timeout: float) -> ExecResult: ...

    def snapshot(self) -> Snapshot:
        """Freeze the workspace and return its final state. No exec is allowed afterwards."""
        ...

    def close(self) -> None: ...
