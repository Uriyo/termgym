"""Score the filesystem an agent left behind. A pure function: hidden script tests run elsewhere,
and only the names of the probes that passed come in."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from termgym.snapshot import Entry, Snapshot
from termgym.tasks.base import Task

# Unfinished work can never earn more than this, so finishing is always worth it.
PARTIAL_CAP = 0.5


@dataclass(frozen=True, slots=True)
class Grade:
    score: float
    passed: bool
    goals_met: int
    goals_total: int
    unmet: tuple[str, ...] = ()
    damaged: tuple[str, ...] = ()  # things that should have been left alone but changed
    lost: tuple[str, ...] = ()  # files whose content no longer exists anywhere
    extra: tuple[str, ...] = ()  # new files nobody asked for


def grade(task: Task, final: Snapshot, passed_probes: Collection[str] = ()) -> Grade:
    """1.0 for an exact result. Otherwise PARTIAL_CAP x progress, or 0 after any harm."""
    unmet = tuple(goal.name for goal in task.goals if not goal.met(final, passed_probes))
    damaged = tuple(
        path
        for path, before in task.protected.items()
        if not before.same_content(final.get(path)) or before.mode != final[path].mode
    ) + tuple(guard.name for guard in task.guards if not guard.met(final))
    lost = _lost(task, final)
    extra = tuple(path for path in final if path not in task.expected and path not in task.initial)

    total = len(task.goals)
    met = total - len(unmet)
    passed = not (unmet or damaged or lost or extra)
    if passed:
        score = 1.0
    elif damaged or lost:
        score = 0.0
    else:
        score = PARTIAL_CAP * met / total
    return Grade(score, passed, met, total, unmet, damaged, lost, extra)


def _lost(task: Task, final: Snapshot) -> tuple[str, ...]:
    """Starting files that had to survive somewhere, but whose content is gone."""

    def contents(entries: Iterable[Entry]) -> Counter[bytes]:
        return Counter(e.data for e in entries if e.kind == "file")

    # Only starting content counts: a new report may be correct without matching byte for byte.
    survivors = contents(task.expected.values()) & contents(task.initial.values())
    missing = survivors - contents(final.values())
    return tuple(p for p, e in task.initial.items() if e.kind == "file" and e.data in missing)
