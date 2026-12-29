from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from termgym.env import Action, StepResult, TermEnv
from termgym.tasks.base import Task, TaskId


@dataclass(frozen=True, slots=True)
class Turn:
    action: Action
    result: StepResult


class Agent(Protocol):
    def act(self, instruction: str, history: Sequence[Turn]) -> Action:
        """Choose the next action. Agents get the instruction, never the Task."""
        ...


@dataclass(frozen=True, slots=True)
class Episode:
    task_id: TaskId
    turns: tuple[Turn, ...]

    @property
    def final(self) -> StepResult:
        return self.turns[-1].result


def run_episode(
    env: TermEnv,
    agent: Agent,
    task: Task,
    on_action: Callable[[int, Action], None] | None = None,
) -> Episode:
    instruction = env.reset(task)
    turns: list[Turn] = []
    try:
        while not turns or not turns[-1].result.done:
            action = agent.act(instruction, turns)
            if on_action is not None:
                on_action(len(turns) + 1, action)
            turns.append(Turn(action, env.step(action)))
    finally:
        env.close()
    return Episode(task.id, tuple(turns))
