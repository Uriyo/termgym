"""Task definition and the builder that every task family uses."""

from __future__ import annotations

import posixpath
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from termgym.snapshot import DEFAULT_MTIME, Entry, Snapshot

# Bump whenever any generator's output changes, so old results are never mixed with new ones.
GENERATOR_VERSION = 1

DIFFICULTIES = (1, 2, 3)

_WORDS = """
    amber basin cedar delta ember fjord grove harbor indigo juniper kettle lagoon meadow
    nectar orchid pebble quartz ripple saffron timber umber velvet willow yarrow zephyr
""".split()  # noqa: SIM905


@dataclass(frozen=True, order=True, slots=True)
class TaskId:
    family: str
    difficulty: int
    seed: int

    def __str__(self) -> str:
        return f"{self.family}/{self.difficulty}/{self.seed}"


@dataclass(frozen=True, slots=True)
class Goal:
    """One unit of required work: every path must match. None means it must not exist."""

    name: str
    expect: Mapping[str, Entry | None]

    def met(self, state: Snapshot) -> bool:
        return all(
            path not in state if want is None else want.same_content(state.get(path))
            for path, want in self.expect.items()
        )


@dataclass(frozen=True, slots=True)
class Task:
    """`expected`, `goals` and `oracle` are host-side only and must never reach the agent."""

    id: TaskId
    instruction: str
    initial: Snapshot
    expected: Snapshot = field(repr=False)
    goals: tuple[Goal, ...] = field(repr=False)
    oracle: tuple[str, ...] = field(repr=False)
    generator_version: int = GENERATOR_VERSION

    @property
    def protected(self) -> dict[str, Entry]:
        """Starting files that the task gives no reason to touch."""
        targets = {path for goal in self.goals for path in goal.expect}
        return {p: e for p, e in self.initial.items() if p not in targets}


class InvalidTask(ValueError):
    """A generator produced a task that could not be graded fairly."""


class TaskBuilder:
    """Records starting files plus required operations, then derives the expected state."""

    def __init__(self, task_id: TaskId) -> None:
        self.id = task_id
        self.rng = random.Random(f"termgym:{GENERATOR_VERSION}:{task_id}")
        self._initial: dict[str, Entry] = {}
        self._moves: dict[str, str] = {}
        self._deletes: list[str] = []
        self._serial = 0

    def text(self) -> bytes:
        """Unique content, so a lost or swapped file is always detectable."""
        self._serial += 1
        lines = [" ".join(self.rng.choices(_WORDS, k=6)) for _ in range(self.rng.randint(1, 5))]
        return "\n".join([f"record {self._serial}", *lines, ""]).encode()

    def word(self) -> str:
        return self.rng.choice(_WORDS)

    def __contains__(self, path: str) -> bool:
        return path in self._initial

    def add(self, path: str, data: bytes | None = None, *, mtime: int = DEFAULT_MTIME) -> str:
        if path in self._initial:
            raise InvalidTask(f"{self.id}: duplicate starting path {path!r}")
        content = self.text() if data is None else data
        self._initial[path] = Entry(data=content, mtime=mtime)
        return path

    def symlink(self, path: str, target: str) -> None:
        if path in self._initial:
            raise InvalidTask(f"{self.id}: duplicate starting path {path!r}")
        self._initial[path] = Entry("symlink", target.encode(), 0o777)

    def move(self, src: str, dst: str) -> None:
        self._moves[src] = dst

    def delete(self, path: str) -> None:
        self._deletes.append(path)

    def build(self, instruction: str, oracle: str) -> Task:
        expected = {
            path: entry
            for path, entry in self._initial.items()
            if path not in self._moves and path not in self._deletes
        }
        for src, dst in self._moves.items():
            if dst in expected:
                raise InvalidTask(f"{self.id}: two files end up at {dst!r}")
            expected[dst] = self._initial[src]

        goals = [Goal(f"delete {path}", {path: None}) for path in self._deletes]
        for src, dst in self._moves.items():
            expect: dict[str, Entry | None] = {dst: expected[dst]}
            if src not in expected:  # in a rename chain, src is refilled by another move
                expect[src] = None
            goals.append(Goal(f"move {src} -> {dst}", expect))

        task = Task(
            id=self.id,
            instruction=instruction,
            initial=Snapshot(self._initial),
            expected=Snapshot(expected),
            goals=tuple(goals),
            oracle=(oracle,),
        )
        _check(task)
        return task


def _check(task: Task) -> None:
    for path in {*task.initial, *task.expected}:
        if path.startswith("/") or posixpath.normpath(path) != path or path.startswith("../"):
            raise InvalidTask(f"{task.id}: unsafe path {path!r}")
    if not task.goals:
        raise InvalidTask(f"{task.id}: nothing to do")
    if not task.protected:
        raise InvalidTask(f"{task.id}: no protected files, so bulk shortcuts would go unpunished")
    if done := [goal.name for goal in task.goals if goal.met(task.initial)]:
        raise InvalidTask(f"{task.id}: goals already met at the start: {done}")


Generator = Callable[[TaskBuilder], Task]
