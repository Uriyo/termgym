"""Pass rates with honest uncertainty. Tasks, not episodes, are the unit of resampling."""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations
from math import comb, sqrt
from statistics import fmean

from termgym.harness.results import Result

_RESAMPLES = 2000
_Z = 1.959964

Interval = tuple[float, float]


@dataclass(frozen=True, slots=True)
class Rate:
    value: float
    low: float
    high: float
    tasks: int


@dataclass(frozen=True, slots=True)
class ModelSummary:
    model: str
    episodes: int
    pass_at_1: Rate
    pass_at_k: Rate | None  # at least one of k attempts passes
    all_k: Rate | None  # all k attempts pass
    score: float
    steps: float
    seconds: float
    cost: float
    outcomes: dict[str, int]
    by_family: dict[str, float]
    by_difficulty: dict[int, float]


@dataclass(frozen=True, slots=True)
class Comparison:
    """Difference in pass@1 (first minus second) on the tasks both models finished."""

    first: str
    second: str
    diff: Rate

    @property
    def clear(self) -> bool:
        return self.diff.low > 0 or self.diff.high < 0


@dataclass(frozen=True, slots=True)
class Summary:
    k: int
    models: tuple[ModelSummary, ...]
    comparisons: tuple[Comparison, ...]


def at_least_one(n: int, passed: int, k: int) -> float:
    """Unbiased estimate that at least one of k attempts passes, from n observed attempts."""
    return 1 - comb(n - passed, k) / comb(n, k)


def every_one(n: int, passed: int, k: int) -> float:
    return comb(passed, k) / comb(n, k)


def bootstrap(values: Sequence[float]) -> Interval:
    """95% percentile interval, resampling tasks. Seeded, so reports are reproducible."""
    rng = random.Random(0)
    n = len(values)
    means = sorted(fmean(rng.choices(values, k=n)) for _ in range(_RESAMPLES))
    return means[int(0.025 * _RESAMPLES)], means[int(0.975 * _RESAMPLES) - 1]


def rate(values: Sequence[float]) -> Rate:
    value = fmean(values)
    if len(set(values)) > 1:
        low, high = bootstrap(values)
    else:
        # With identical values a bootstrap claims perfect certainty, so use Wilson instead.
        n = len(values)
        centre = (value + _Z**2 / (2 * n)) / (1 + _Z**2 / n)
        half = _Z / (1 + _Z**2 / n) * sqrt(value * (1 - value) / n + _Z**2 / (4 * n * n))
        low, high = max(0.0, centre - half), min(1.0, centre + half)
    return Rate(value, low, high, len(values))


def _mean_by[K](tasks: dict[K, list[float]]) -> dict[K, float]:
    return {key: fmean(values) for key, values in tasks.items()}


def summarise(results: Sequence[Result], models: Sequence[str], k: int) -> Summary:
    grouped: dict[str, dict[str, list[Result]]] = {name: defaultdict(list) for name in models}
    for result in results:
        grouped[result.model][result.task].append(result)

    summaries = []
    for name in models:
        tasks = grouped[name]
        if not tasks:
            continue
        rows = [row for attempts in tasks.values() for row in attempts]
        counts = [(len(a), sum(r.passed for r in a)) for a in tasks.values()]
        full = [(n, passed) for n, passed in counts if n >= k]
        families: dict[str, list[float]] = defaultdict(list)
        levels: dict[int, list[float]] = defaultdict(list)
        outcomes: dict[str, int] = defaultdict(int)
        for attempts in tasks.values():
            passed = fmean(r.passed for r in attempts)
            families[attempts[0].family].append(passed)
            levels[attempts[0].difficulty].append(passed)
        for row in rows:
            outcomes[row.outcome] += 1
        summaries.append(
            ModelSummary(
                model=name,
                episodes=len(rows),
                pass_at_1=rate([passed / n for n, passed in counts]),
                pass_at_k=rate([at_least_one(*c, k) for c in full]) if k > 1 and full else None,
                all_k=rate([every_one(*c, k) for c in full]) if k > 1 and full else None,
                score=fmean(r.score for r in rows),
                steps=fmean(r.steps for r in rows),
                seconds=fmean(r.seconds for r in rows),
                cost=sum(r.cost for r in rows),
                outcomes=dict(outcomes),
                by_family=_mean_by(families),
                by_difficulty=_mean_by(dict(sorted(levels.items()))),
            )
        )

    comparisons = []
    for first, second in combinations([s.model for s in summaries], 2):
        a, b = grouped[first], grouped[second]
        diffs = [
            fmean(r.passed for r in a[task]) - fmean(r.passed for r in b[task])
            for task in a
            if task in b
        ]
        if diffs:
            low, high = bootstrap(diffs)
            comparisons.append(Comparison(first, second, Rate(fmean(diffs), low, high, len(diffs))))
    return Summary(k, tuple(summaries), tuple(comparisons))
