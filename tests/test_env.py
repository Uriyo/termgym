"""Episode loop behaviour, using an in-memory sandbox."""

import pytest

from termgym.env import Bash, Limits, Submit, TermEnv
from termgym.sandbox import ExecResult, SandboxError, WorkspaceTooLarge
from termgym.snapshot import Snapshot
from termgym.tasks import make_task

TASK = make_task("rename", 1, 0)


class FakeSandbox:
    def __init__(self, result: ExecResult | None = None, final: Snapshot | None = None) -> None:
        self.result = result or ExecResult("hi\n", 0)
        self.final = final
        self.error: Exception | None = None
        self.closed = False

    def start(self, initial: Snapshot) -> None:
        self.final = self.final or initial

    def exec(self, command: str, timeout: float) -> ExecResult:
        return self.result

    def snapshot(self) -> Snapshot:
        if self.error:
            raise self.error
        assert self.final is not None
        return self.final

    def close(self) -> None:
        self.closed = True


def test_submit_grades_and_closes() -> None:
    box = FakeSandbox(final=TASK.expected)
    env = TermEnv(lambda: box)
    assert env.reset(TASK) == TASK.instruction
    middle = env.step(Bash("ls"))
    assert (middle.reward, middle.done, middle.observation) == (0.0, False, "hi\n[exit code 0]")
    last = env.step(Submit())
    assert (last.reward, last.done, last.stop_reason) == (1.0, True, "submitted")
    assert box.closed
    with pytest.raises(RuntimeError):
        env.step(Submit())


def test_step_limit_ends_the_episode_and_still_grades() -> None:
    env = TermEnv(lambda: FakeSandbox(final=TASK.expected), Limits(max_steps=2))
    env.reset(TASK)
    assert not env.step(Bash("a")).done
    last = env.step(Bash("b"))
    assert (last.done, last.stop_reason, last.reward) == (True, "step_limit", 1.0)


def test_infrastructure_failure_is_raised_not_scored() -> None:
    box = FakeSandbox()
    box.error = SandboxError("daemon went away")
    env = TermEnv(lambda: box)
    env.reset(TASK)
    with pytest.raises(SandboxError):
        env.step(Submit())
    assert box.closed


def test_oversized_workspace_scores_zero() -> None:
    box = FakeSandbox()
    box.error = WorkspaceTooLarge()
    env = TermEnv(lambda: box)
    env.reset(TASK)
    last = env.step(Submit())
    assert (last.reward, last.done) == (0.0, True)


def test_observation_reports_timeouts_and_truncation() -> None:
    env = TermEnv(lambda: FakeSandbox(ExecResult("partial", None, truncated=True)))
    env.reset(TASK)
    assert env.step(Bash("x")).observation == (
        "partial\n[output truncated]\n[killed: limit is 10s per command]"
    )
