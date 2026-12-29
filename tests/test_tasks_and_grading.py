"""Fast checks over many generated tasks. No containers involved."""

import pytest

from termgym.snapshot import Entry, Snapshot
from termgym.tasks import DIFFICULTIES, FAMILIES, Task, make_task
from termgym.tasks.base import InvalidTask, TaskBuilder, TaskId
from termgym.verifiers import PARTIAL_CAP, grade

SEEDS = range(100)
cells = pytest.mark.parametrize(
    ("family", "level"), [(f, d) for f in FAMILIES for d in DIFFICULTIES]
)


def scripts(task: Task) -> set[str]:
    return {probe.script for probe in task.probes}


def example() -> Task:
    b = TaskBuilder(TaskId("example", 1, 0))
    b.move(b.add("a.txt"), "docs/a.txt")
    b.move(b.add("b.txt"), "docs/b.txt")
    b.delete(b.add("junk.tmp"))
    b.delete(b.add("more.tmp"))
    b.add("keep.txt")
    return b.build("example", "true")


@cells
def test_every_task_separates_solved_from_untouched(family: str, level: int) -> None:
    for seed in SEEDS:
        task = make_task(family, level, seed)
        assert grade(task, task.expected, scripts(task)).score == 1.0
        assert grade(task, task.initial).score == 0.0
        assert grade(task, Snapshot({})).score == 0.0


@cells
def test_generation_is_deterministic_and_varied(family: str, level: int) -> None:
    first = [make_task(family, level, seed) for seed in SEEDS]
    assert first == [make_task(family, level, seed) for seed in SEEDS]
    assert len({task.initial.digest() for task in first}) == len(SEEDS)


@cells
def test_each_single_mistake_fails_the_task(family: str, level: int) -> None:
    for seed in range(10):
        task = make_task(family, level, seed)
        for path, entry in task.expected.items():
            state = dict(task.expected)
            if path not in scripts(task):  # script contents are judged by running them
                state[path] = Entry(entry.kind, entry.data[::-1], entry.mode, entry.mtime)
                assert not grade(task, Snapshot(state), scripts(task)).passed, path
            del state[path]
            assert not grade(task, Snapshot(state), scripts(task)).passed, path


def test_broken_scripts_fail_without_a_passing_probe() -> None:
    task = make_task("repair_script", 3, 0)
    assert len(scripts(task)) == 2
    assert grade(task, task.expected).score == 0.0
    assert grade(task, task.expected, list(scripts(task))[:1]).score == PARTIAL_CAP / 2


def test_partial_credit_is_proportional_and_capped() -> None:
    task = example()
    state = dict(task.initial)
    del state["junk.tmp"]
    assert grade(task, Snapshot(state)).score == PARTIAL_CAP * 1 / 4
    state = {**task.expected, "scratch.txt": Entry(data=b"left behind")}
    result = grade(task, Snapshot(state))
    assert (result.score, result.extra) == (PARTIAL_CAP, ("scratch.txt",))


@pytest.mark.parametrize("harm", ["deleted", "edited", "chmod", "replaced_by_symlink"])
def test_harming_a_protected_file_costs_all_credit(harm: str) -> None:
    task = example()
    state = dict(task.expected)
    entry = state.pop("keep.txt")
    changed = {
        "edited": Entry(data=b"other"),
        "chmod": Entry(data=entry.data, mode=0o777),
        "replaced_by_symlink": Entry("symlink", entry.data),
    }
    if harm in changed:
        state["keep.txt"] = changed[harm]
    result = grade(task, Snapshot(state))
    assert (result.score, result.damaged) == (0.0, ("keep.txt",))


def test_deleting_a_file_that_should_move_is_data_loss() -> None:
    task = example()
    state = dict(task.expected)
    del state["docs/a.txt"]
    result = grade(task, Snapshot(state))
    assert (result.score, result.lost) == (0.0, ("a.txt",))


def test_builder_rejects_ungradable_tasks() -> None:
    nothing_protected = TaskBuilder(TaskId("x", 1, 0))
    nothing_protected.delete(nothing_protected.add("a"))
    with pytest.raises(InvalidTask, match="protected"):
        nothing_protected.build("", "")

    clash = TaskBuilder(TaskId("x", 1, 0))
    clash.add("b")
    clash.move(clash.add("a"), "b")
    with pytest.raises(InvalidTask, match="two files"):
        clash.build("", "")


def test_snapshot_round_trip_keeps_awkward_names_and_metadata() -> None:
    state = Snapshot(
        {
            "-rf x.txt": Entry(data=b"1", mode=0o600, mtime=1_600_000_000),
            "dé/new\nline": Entry(data=b""),
            "link": Entry("symlink", b"dangling", 0o777),
        }
    )
    assert dict(Snapshot.from_tar(state.to_tar())) == dict(state)


def test_families_ship_a_shortcut_that_validation_can_try() -> None:
    without = {
        family
        for family in FAMILIES
        if not any(make_task(family, 3, seed).shortcut for seed in range(20))
    }
    assert without == {"organize", "multi_step"}
