"""Scripted stand-ins for models, so the whole harness can be tried and tested for free."""

from __future__ import annotations

import random
import time
from collections.abc import Sequence

from termgym.agents import SCRIPTED, ScriptedAgent, Turn
from termgym.agents.models import Meter
from termgym.env import Action, Bash
from termgym.harness.config import ConfigError, ModelConfig
from termgym.harness.results import Usage
from termgym.tasks import Task

_FAILURES = ("null", "shortcut", "delete_everything", "placeholder_outputs", "reset_metadata")


class DemoAgent:
    """Solves a task with probability skill ** difficulty, and otherwise fails in some way."""

    def __init__(self, config: ModelConfig, task: Task, sample: int, meter: Meter) -> None:
        params = {"skill": 0.8, "delay": 0.0, **config.params}
        if unknown := set(params) - {"skill", "delay"}:
            raise ConfigError(f"{config.name}: unknown demo setting {', '.join(sorted(unknown))}")
        self.stop: str | None = None
        self._meter, self._delay = meter, float(params["delay"])
        self._rng = random.Random(f"{config.name}:{task.id}:{sample}")
        good = self._rng.random() < float(params["skill"]) ** task.id.difficulty
        choices = ["oracle"] if good else self._rng.sample(_FAILURES, k=len(_FAILURES))
        agents = (SCRIPTED[name](task) for name in choices)
        self._script: ScriptedAgent = next(agent for agent in agents if agent is not None)

    def act(self, instruction: str, history: Sequence[Turn]) -> Action:
        self._meter.before_call()
        time.sleep(self._delay * self._rng.uniform(0.5, 1.5))
        self._meter.add(Usage(input=1500 + 400 * len(history), output=self._rng.randint(100, 500)))
        if not history:
            return Bash("ls -la", "(demo) Looking at the files first.")
        return self._script.act(instruction, history[1:])
