import pytest

from termgym import benchmark
from termgym.benchmark import HELD_OUT, SEEDS, BenchmarkMismatch, split_ids
from termgym.tasks import DIFFICULTIES, FAMILIES, make_task


def test_frozen_benchmark_is_unchanged() -> None:
    """If this fails, generator output changed: bump GENERATOR_VERSION and freeze a new set."""
    tasks = benchmark.load("v0.1")
    assert len(tasks) == len(FAMILIES) * len(DIFFICULTIES) * 10 == 300


def test_changed_generator_is_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(benchmark, "make_task", lambda f, d, s: make_task(f, d, s + 1))
    with pytest.raises(BenchmarkMismatch):
        benchmark.load("v0.1")


def test_splits_do_not_overlap() -> None:
    ranges = list(SEEDS.values())
    assert len(set().union(*ranges)) == sum(map(len, ranges))
    assert not {task_id.family for task_id in split_ids("train", 1)} & HELD_OUT
    assert {task_id.family for task_id in split_ids("test", 1)} == set(FAMILIES)


def test_no_benchmark_task_appears_in_training_data() -> None:
    def key(family: str, level: int, seed: int) -> tuple[str, str]:
        task = make_task(family, level, seed)
        return task.instruction, task.initial.digest()

    train = {key(i.family, i.difficulty, i.seed) for i in split_ids("train", 50)}
    assert not train & {(t.instruction, t.initial.digest()) for t in benchmark.load()}
