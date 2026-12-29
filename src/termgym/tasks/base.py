"""Task definition and the builder that every task family uses."""

from __future__ import annotations

import hashlib
import posixpath
import random
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field

from termgym.snapshot import DEFAULT_MTIME, Entry, Snapshot
from termgym.tasks.checks import Absent, Check, Content, ContentAndMode, LinkTo

# Bump whenever any generator's output changes, so old results are never mixed with new ones.
GENERATOR_VERSION = 2

DIFFICULTIES = (1, 2, 3)

# Added to every instruction, because the grader enforces it on every task.
HOUSE_RULES = (
    "Do not change anything else, and do not leave extra files behind in the current directory. "
    "Use /tmp if you need temporary files."
)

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
class ProbeCase:
    """Run `bash <script> <args>` next to `files`; stdout must equal `stdout`."""

    args: str
    files: Snapshot
    stdout: str


@dataclass(frozen=True, slots=True)
class Probe:
    """Hidden tests for a script the agent had to fix. They run in a fresh sandbox."""

    script: str
    cases: tuple[ProbeCase, ...]


@dataclass(frozen=True, slots=True)
class Goal:
    """One unit of required work: every check must hold, and the probe (if any) must pass."""

    name: str
    expect: Mapping[str, Check]
    probe: Probe | None = None

    def met(self, state: Snapshot, passed_probes: Collection[str] = ()) -> bool:
        if self.probe is not None and self.probe.script not in passed_probes:
            return False
        return all(check.holds(state.get(path)) for path, check in self.expect.items())


@dataclass(frozen=True, slots=True)
class Task:
    """Everything after `initial` is host-side only and must never reach the agent."""

    id: TaskId
    instruction: str
    initial: Snapshot
    expected: Snapshot = field(repr=False)
    goals: tuple[Goal, ...] = field(repr=False)
    guards: tuple[Goal, ...] = field(repr=False)  # true at the start, and must stay true
    oracle: str = field(repr=False)
    shortcut: str | None = field(default=None, repr=False)  # a lazy solution that must fail
    generator_version: int = GENERATOR_VERSION

    @property
    def protected(self) -> dict[str, Entry]:
        """Starting files that the task gives no reason to touch."""
        targets = {path for goal in (*self.goals, *self.guards) for path in goal.expect}
        return {p: e for p, e in self.initial.items() if p not in targets}

    @property
    def probes(self) -> tuple[Probe, ...]:
        return tuple(goal.probe for goal in self.goals if goal.probe is not None)

    def digest(self) -> str:
        """Covers what the agent sees and how it is graded."""
        parts = (self.instruction, self.initial, self.expected, self.goals, self.guards)
        return hashlib.sha256(repr(parts).encode()).hexdigest()


class InvalidTask(ValueError):
    """A generator produced a task that could not be graded fairly."""


class TaskBuilder:
    """Records starting files plus required operations, then derives the expected state."""

    def __init__(self, task_id: TaskId) -> None:
        self.id = task_id
        self.rng = random.Random(f"termgym:{GENERATOR_VERSION}:{task_id}")
        self._initial: dict[str, Entry] = {}
        self._moves: dict[str, str] = {}
        self._changes: dict[str, Entry | None] = {}
        self._goals: list[Goal] = []
        self._guards: list[Goal] = []
        self._serial = 0

    def text(self) -> bytes:
        """Unique content, so a lost or swapped file is always detectable."""
        self._serial += 1
        lines = [" ".join(self.rng.choices(_WORDS, k=6)) for _ in range(self.rng.randint(1, 5))]
        return "\n".join([f"record {self._serial}", *lines, ""]).encode()

    def word(self) -> str:
        return self.rng.choice(_WORDS)

    def add(
        self,
        path: str,
        data: bytes | None = None,
        *,
        mode: int = 0o644,
        mtime: int = DEFAULT_MTIME,
    ) -> str:
        return self._start(path, Entry("file", self.text() if data is None else data, mode, mtime))

    def symlink(self, path: str, target: str) -> str:
        return self._start(path, Entry("symlink", target.encode(), 0o777))

    def _start(self, path: str, entry: Entry) -> str:
        if path in self._initial:
            raise InvalidTask(f"{self.id}: duplicate starting path {path!r}")
        self._initial[path] = entry
        return path

    # Required operations. Each one states the end result and how to recognise it.

    def move(self, src: str, dst: str) -> None:
        self._moves[src] = dst

    def delete(self, path: str) -> None:
        self._change(path, None)
        self._goals.append(Goal(f"delete {path}", {path: Absent()}))

    def write(self, path: str, reference: bytes, check: Check | None = None) -> None:
        """Create a new file. `check` accepts equivalent forms; the default is an exact match."""
        if path in self._initial:
            raise InvalidTask(f"{self.id}: {path!r} already exists")
        entry = Entry(data=reference)
        self._change(path, entry)
        self._goals.append(Goal(f"write {path}", {path: check or Content(entry)}))

    def edit(
        self,
        path: str,
        reference: bytes,
        goals: Mapping[str, Check],
        guard: Check,
        probe: Probe | None = None,
    ) -> None:
        """Change part of a file. `guard` describes the part that has to survive."""
        old = self._initial[path]
        self._change(path, Entry(old.kind, reference, old.mode, old.mtime))
        self._goals += [Goal(name, {path: check}, probe) for name, check in goals.items()]
        self._guards.append(Goal(f"rest of {path}", {path: guard}))

    def chmod(self, path: str, mode: int) -> None:
        old = self._initial[path]
        entry = Entry(old.kind, old.data, mode, old.mtime)
        self._change(path, entry)
        self._goals.append(Goal(f"chmod {mode:o} {path}", {path: ContentAndMode(entry)}))

    def link(self, path: str, target: str) -> None:
        """Replace a file with a symbolic link to `target` (relative to the workspace)."""
        relative = posixpath.relpath(target, posixpath.dirname(path) or ".")
        self._change(path, Entry("symlink", relative.encode(), 0o777))
        self._goals.append(Goal(f"link {path} -> {target}", {path: LinkTo(path, target)}))

    def _change(self, path: str, entry: Entry | None) -> None:
        if path in self._changes:
            raise InvalidTask(f"{self.id}: {path!r} is changed twice")
        self._changes[path] = entry

    def build(self, instruction: str, oracle: str, shortcut: str | None = None) -> Task:
        expected = {p: e for p, e in self._initial.items() if p not in self._moves}
        for path, entry in self._changes.items():
            expected.pop(path, None)
            if entry is not None:
                expected[path] = entry
        for src, dst in self._moves.items():
            if dst in expected:
                raise InvalidTask(f"{self.id}: two files end up at {dst!r}")
            expected[dst] = self._initial[src]
        moves = []
        for src, dst in self._moves.items():
            expect: dict[str, Check] = {dst: Content(expected[dst])}
            if src not in expected:  # in a rename chain, src is refilled by another move
                expect[src] = Absent()
            moves.append(Goal(f"move {src} -> {dst}", expect))

        task = Task(
            id=self.id,
            instruction=f"{instruction}\n\n{HOUSE_RULES}",
            initial=Snapshot(self._initial),
            expected=Snapshot(expected),
            goals=(*self._goals, *moves),
            guards=tuple(self._guards),
            oracle=oracle,
            shortcut=shortcut,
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
    probes = {probe.script for probe in task.probes}
    if done := [goal.name for goal in task.goals if goal.met(task.initial)]:
        raise InvalidTask(f"{task.id}: goals already met at the start: {done}")
    if bad := [goal.name for goal in task.goals if not goal.met(task.expected, probes)]:
        raise InvalidTask(f"{task.id}: the expected result does not meet {bad}")
    for state in (task.initial, task.expected):
        if bad := [guard.name for guard in task.guards if not guard.met(state)]:
            raise InvalidTask(f"{task.id}: guards broken from the start: {bad}")


Generator = Callable[[TaskBuilder], Task]
