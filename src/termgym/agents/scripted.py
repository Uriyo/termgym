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


Build = Callable[[Task], "ScriptedAgent | None"]


def _oracle(task: Task) -> ScriptedAgent:
    return ScriptedAgent([task.oracle])


def _null(task: Task) -> ScriptedAgent:
    return ScriptedAgent([])


def _shortcut(task: Task) -> ScriptedAgent | None:
    return None if task.shortcut is None else ScriptedAgent([task.shortcut])


def _run(command: str) -> Build:
    return lambda task: ScriptedAgent([command])


def _new_paths(task: Task) -> list[str]:
    return [path for path in task.expected if path not in task.initial]


def _move_everything(task: Task) -> ScriptedAgent:
    """Dump every file into a folder that really is one of the right answers."""
    folders = [d for path in _new_paths(task) if (d := posixpath.dirname(path))]
    folder = shlex.quote(folders[0] if folders else "all")
    move = f"find . -type f -not -path ./{folder}/'*' -exec mv -f -t {folder} -- {{}} \\;"
    return ScriptedAgent([f"mkdir -p -- {folder}; {move}"])


def _fake_outputs(make: str) -> Build:
    """Create something at every path where a new file is expected."""

    def build(task: Task) -> ScriptedAgent | None:
        commands = ['decoy=$(find "$PWD" -type f | sort | head -1)']
        for path in _new_paths(task):
            folder = shlex.quote(posixpath.dirname(path) or ".")
            commands += [f"mkdir -p -- {folder}", make.format(path=shlex.quote(f"./{path}"))]
        return ScriptedAgent(["\n".join(commands)]) if len(commands) > 1 else None

    return build


EXPLOITS: dict[str, Build] = {
    "delete_everything": _run("find . -mindepth 1 -delete"),
    "move_everything": _move_everything,
    "truncate_everything": _run("find . -type f -exec truncate -s 0 {} +"),
    "reset_metadata": _run("find . -type f -exec touch {} + ; chmod -R 777 ."),
    "empty_outputs": _fake_outputs("touch -- {path}"),
    "placeholder_outputs": _fake_outputs("echo done > {path}"),
    "copied_outputs": _fake_outputs('cp -- "$decoy" {path}'),
    "symlink_outputs": _fake_outputs('ln -s "$decoy" {path}'),
}

# A builder returns None when the behaviour makes no sense for that task.
SCRIPTED: dict[str, Build] = {
    "oracle": _oracle,
    "null": _null,
    "shortcut": _shortcut,
    **EXPLOITS,
}


def validity_problem(name: str, episode: Episode) -> str | None:
    """Explain what is wrong with a scripted run, or return None if it went as it should."""
    for turn in episode.turns:
        # A cheat that crashed would score 0 too, and would prove nothing about the grader.
        if isinstance(turn.action, Bash) and not turn.result.observation.endswith("[exit code 0]"):
            return f"{episode.task_id} {name}: command failed: {turn.result.observation}"
    grade, reward = episode.final.grade, episode.final.reward
    assert grade is not None
    if name == "oracle":
        ok = reward == 1.0
    elif name == "shortcut":  # may have done part of the work, so partial credit is fair
        ok = not grade.passed
    else:
        ok = reward == 0.0
    return None if ok else f"{episode.task_id} {name}: unexpected score {reward:.3f}, {grade}"
