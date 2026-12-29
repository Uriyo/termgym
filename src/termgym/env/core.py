"""The episode loop: reset, step, submit."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from termgym.sandbox.base import ExecResult, Sandbox, WorkspaceTooLarge
from termgym.snapshot import Entry, Snapshot
from termgym.tasks.base import ProbeCase, Task
from termgym.verifiers import Grade, grade

StopReason = Literal["submitted", "step_limit"]


@dataclass(frozen=True, slots=True)
class Bash:
    command: str
    note: str = ""  # what the agent said or thought before acting; kept for the transcript


@dataclass(frozen=True, slots=True)
class Submit:
    summary: str = ""
    note: str = ""


Action = Bash | Submit


@dataclass(frozen=True, slots=True)
class Limits:
    max_steps: int = 30
    command_timeout: float = 10.0


@dataclass(frozen=True, slots=True)
class StepResult:
    observation: str
    reward: float = 0.0
    done: bool = False
    stop_reason: StopReason | None = None
    grade: Grade | None = None


class TermEnv:
    """Reward is sparse: 0 on every step until the last, which carries the grade.

    SandboxError propagates to the caller. An infrastructure failure must be retried or
    dropped, never recorded as a score of 0.
    """

    def __init__(self, make_sandbox: Callable[[], Sandbox], limits: Limits | None = None) -> None:
        self._make_sandbox = make_sandbox
        self.limits = limits or Limits()
        self._sandbox: Sandbox | None = None
        self._task: Task | None = None
        self._steps = 0

    def reset(self, task: Task) -> str:
        self.close()
        self._sandbox = self._make_sandbox()
        try:
            self._sandbox.start(task.initial)
        except BaseException:
            self.close()
            raise
        self._task, self._steps = task, 0
        return task.instruction

    def step(self, action: Action) -> StepResult:
        if self._sandbox is None or self._task is None:
            raise RuntimeError("call reset() before step()")
        if isinstance(action, Submit):
            return self._finish(self._sandbox, self._task, "Submitted.", "submitted")
        self._steps += 1
        result = self._sandbox.exec(action.command, self.limits.command_timeout)
        observation = self._describe(result)
        if self._steps >= self.limits.max_steps:
            return self._finish(self._sandbox, self._task, observation, "step_limit")
        return StepResult(observation)

    def close(self) -> None:
        sandbox, self._sandbox, self._task = self._sandbox, None, None
        if sandbox is not None:
            sandbox.close()

    def _finish(
        self, sandbox: Sandbox, task: Task, observation: str, reason: StopReason
    ) -> StepResult:
        try:
            final = sandbox.snapshot()
            result = grade(task, final, self._run_probes(task, final))
        except WorkspaceTooLarge:
            total = len(task.goals)
            unmet = tuple(goal.name for goal in task.goals)
            result = Grade(0.0, False, 0, total, unmet=unmet, extra=("<workspace too large>",))
        finally:
            self.close()
        return StepResult(observation, result.score, True, reason, result)

    def _run_probes(self, task: Task, final: Snapshot) -> set[str]:
        """Run hidden tests in a fresh sandbox, so nothing the agent set up can interfere."""
        passed: set[str] = set()
        for probe in task.probes:
            entry = final.get(probe.script)
            if entry is None or entry.kind != "file":
                continue
            files = {"script.sh": Entry(data=entry.data)}
            for index, case in enumerate(probe.cases):
                files |= {f"case{index}/{path}": item for path, item in case.files.items()}
            sandbox = self._make_sandbox()
            try:
                sandbox.start(Snapshot(files))
                if all(self._case_passes(sandbox, i, case) for i, case in enumerate(probe.cases)):
                    passed.add(probe.script)
            finally:
                sandbox.close()
        return passed

    def _case_passes(self, sandbox: Sandbox, index: int, case: ProbeCase) -> bool:
        command = f"cd case{index} && bash ../script.sh {case.args} 2>/dev/null"
        result = sandbox.exec(command, self.limits.command_timeout)
        return result.exit_code == 0 and result.output.rstrip() == case.stdout.rstrip()

    def _describe(self, result: ExecResult) -> str:
        parts = [result.output.rstrip("\n")] if result.output.strip() else []
        if result.truncated:
            parts.append("[output truncated]")
        if result.timed_out:
            parts.append(f"[killed: limit is {self.limits.command_timeout:g}s per command]")
        else:
            parts.append(f"[exit code {result.exit_code}]")
        return "\n".join(parts)

    def __enter__(self) -> TermEnv:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
