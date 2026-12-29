"""Task families and the registry that turns a TaskId into a Task."""

from termgym.tasks import (
    archives,
    dedupe,
    edit_config,
    extract_text,
    find_clean,
    multi_step,
    organize,
    permissions,
    rename,
    repair_script,
)
from termgym.tasks.base import DIFFICULTIES, Generator, Task, TaskBuilder, TaskId

FAMILIES: dict[str, Generator] = {
    "organize": organize.generate,
    "find_clean": find_clean.generate,
    "rename": rename.generate,
    "extract_text": extract_text.generate,
    "edit_config": edit_config.generate,
    "permissions": permissions.generate,
    "archives": archives.generate,
    "dedupe": dedupe.generate,
    "repair_script": repair_script.generate,
    "multi_step": multi_step.generate,
}


def make_task(family: str, difficulty: int, seed: int) -> Task:
    if family not in FAMILIES:
        raise ValueError(f"unknown family {family!r}; choose from {', '.join(FAMILIES)}")
    if difficulty not in DIFFICULTIES:
        raise ValueError(f"difficulty must be one of {DIFFICULTIES}, got {difficulty}")
    return FAMILIES[family](TaskBuilder(TaskId(family, difficulty, seed)))


__all__ = ["DIFFICULTIES", "FAMILIES", "Task", "TaskId", "make_task"]
