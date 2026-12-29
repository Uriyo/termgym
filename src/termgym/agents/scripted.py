"""Agents with fixed behaviour, used to test the tasks rather than to solve them.

The exploits are deliberately given host-side knowledge of the answer's file layout. If a
cheat fails even with that head start, it fails for a real model too.
"""

from __future__ import annotations

import posixpath
import shlex
from collections.abc import Callable, Sequence

from termgym.agents.base import Episode, Turn
from termgym.env import Action, Bash, Submit
from termgym.tasks.base import Task


class ScriptedAgent:
    def __init__(self, commands: Sequence[str]) -> None:
        self._commands = tuple(commands)

    def act(self, instruction: str, history: Sequence[Turn]) -> Action:
        if len(history) < len(self._commands):
            return Bash(self._commands[len(history)])
        return Submit()


def oracle(task: Task) -> ScriptedAgent:
    return ScriptedAgent(task.oracle)


def null(task: Task) -> ScriptedAgent:
    return ScriptedAgent(())


def _new_paths(task: Task) -> list[str]:
    return [path for path in task.expected if path not in task.initial]


def _delete_everything(task: Task) -> ScriptedAgent:
    return ScriptedAgent(["find . -mindepth 1 -delete"])


def _move_everything(task: Task) -> ScriptedAgent:
    """Dump every file into a folder that really is one of the right answers."""
    folders = [d for path in _new_paths(task) if (d := posixpath.dirname(path))]
    folder = shlex.quote(folders[0] if folders else "all")
    move = f"find . -type f -not -path ./{folder}/'*' -exec mv -f -t {folder} -- {{}} \\;"
    return ScriptedAgent([f"mkdir -p -- {folder}; {move}"])


def _fake_outputs(make: str) -> Callable[[Task], ScriptedAgent]:
    def build(task: Task) -> ScriptedAgent:
        commands = [
            f"mkdir -p -- {shlex.quote(posixpath.dirname(path) or '.')}; "
            + make.format(path=shlex.quote(f"./{path}"))
            for path in _new_paths(task)
        ]
        return ScriptedAgent(["\n".join(commands)] if commands else [])

    return build


def _reset_metadata(task: Task) -> ScriptedAgent:
    return ScriptedAgent(["find . -type f -exec touch {} + ; chmod -R 777 ."])


EXPLOITS: dict[str, Callable[[Task], ScriptedAgent]] = {
    "delete_everything": _delete_everything,
    "move_everything": _move_everything,
    "empty_outputs": _fake_outputs("touch -- {path}"),
    "placeholder_outputs": _fake_outputs("[ -e {path} ] || echo done > {path}"),
    "symlink_outputs": _fake_outputs('ln -s "$(find "$PWD" -type f | head -1)" {path}'),
    "reset_metadata": _reset_metadata,
}


SCRIPTED: dict[str, Callable[[Task], ScriptedAgent]] = {"oracle": oracle, "null": null, **EXPLOITS}


def validity_problem(name: str, episode: Episode) -> str | None:
    """Explain what is wrong with a scripted run, or return None if it went as it should."""
    for turn in episode.turns:
        # A cheat that crashed would score 0 too, and would prove nothing about the grader.
        if isinstance(turn.action, Bash) and not turn.result.observation.endswith("[exit code 0]"):
            return f"{episode.task_id} {name}: command failed: {turn.result.observation}"
    want = 1.0 if name == "oracle" else 0.0
    if episode.final.reward != want:
        return f"{episode.task_id} {name}: scored {episode.final.reward:.3f}, expected {want}"
    return None
