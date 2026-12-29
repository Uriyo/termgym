"""Train/dev/test splits and frozen, versioned benchmark sets."""

from __future__ import annotations

import json
from collections.abc import Iterator
from importlib import resources
from typing import Literal

from termgym.tasks import DIFFICULTIES, FAMILIES, Task, TaskId, make_task
from termgym.tasks.base import GENERATOR_VERSION

Split = Literal["train", "dev", "test"]

SEEDS: dict[Split, range] = {
    "train": range(0, 100_000),
    "dev": range(100_000, 110_000),
    "test": range(110_000, 120_000),
}

# Never used for training, so they measure transfer to unseen kinds of work.
HELD_OUT = frozenset({"dedupe", "repair_script"})

LATEST = "v0.1"
_TASKS_PER_CELL = 10


class BenchmarkMismatch(RuntimeError):
    """The code no longer generates the tasks that were frozen."""


def split_ids(split: Split, per_cell: int) -> Iterator[TaskId]:
    """The first `per_cell` seeds of a split, for each family and difficulty it covers."""
    seeds = SEEDS[split]
    if per_cell > len(seeds):
        raise ValueError(f"the {split} split has only {len(seeds)} seeds")
    for family in FAMILIES:
        if split == "train" and family in HELD_OUT:
            continue
        for difficulty in DIFFICULTIES:
            for seed in seeds[:per_cell]:
                yield TaskId(family, difficulty, seed)


def freeze(version: str) -> str:
    """Describe a new benchmark as JSON: task ids plus a digest of each task."""
    tasks = {
        str(task_id): make_task(task_id.family, task_id.difficulty, task_id.seed).digest()
        for task_id in split_ids("test", _TASKS_PER_CELL)
    }
    manifest = {"version": version, "generator_version": GENERATOR_VERSION, "tasks": tasks}
    return json.dumps(manifest, indent=1) + "\n"


def load(version: str = LATEST) -> list[Task]:
    """Regenerate a frozen benchmark and verify that every task is unchanged."""
    file = resources.files("termgym") / "benchmarks" / f"{version}.json"
    manifest = json.loads(file.read_text())
    tasks = []
    for name, digest in manifest["tasks"].items():
        family, difficulty, seed = name.split("/")
        task = make_task(family, int(difficulty), int(seed))
        if task.digest() != digest:
            raise BenchmarkMismatch(
                f"{name} differs from benchmark {version}, which was frozen with generator "
                f"version {manifest['generator_version']} (this is {GENERATOR_VERSION})"
            )
        tasks.append(task)
    return tasks
