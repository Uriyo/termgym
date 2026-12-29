"""Eval configuration, read from TOML. Unknown keys are errors, so typos never pass silently."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from termgym import benchmark
from termgym.env import Limits
from termgym.tasks import FAMILIES, Task

PROVIDERS = ("anthropic", "openai", "demo")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Price:
    """US dollars per million tokens."""

    input: float = 0.0
    output: float = 0.0
    cache_read: float = 0.0
    cache_write: float = 0.0


@dataclass(frozen=True, slots=True)
class ModelConfig:
    name: str
    provider: str
    model: str
    price: Price | None = None  # required, unless the model is free to run
    free: bool = False
    effort: str | None = None  # anthropic only
    thinking: bool = True  # anthropic only; turn off for models without adaptive thinking
    max_tokens: int = 16_000
    base_url: str | None = None  # openai only, for compatible servers
    api_key_env: str | None = None  # openai only: the name of the variable, never the key
    params: dict[str, Any] = field(default_factory=dict)  # extra request fields


@dataclass(frozen=True, slots=True)
class RunConfig:
    name: str
    models: tuple[ModelConfig, ...]
    max_usd: float  # no default: spending needs an explicit decision
    benchmark: str = benchmark.LATEST
    per_cell: int = 10  # tasks for each family and difficulty
    families: tuple[str, ...] = tuple(FAMILIES)
    samples: int = 1  # attempts per task, which is also the k in pass@k
    workers: int = 6
    limits: Limits = field(default_factory=Limits)

    @property
    def is_demo(self) -> bool:
        return any(model.provider == "demo" for model in self.models)

    def tasks(self) -> list[Task]:
        seen: dict[tuple[str, int], int] = {}
        chosen = []
        for task in benchmark.load(self.benchmark):
            cell = (task.id.family, task.id.difficulty)
            seen[cell] = seen.get(cell, 0) + 1
            if task.id.family in self.families and seen[cell] <= self.per_cell:
                chosen.append(task)
        return chosen


def _build[T](cls: type[T], raw: Any, where: str) -> T:
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} must be a table")
    known = {f.name for f in fields(cls)}  # type: ignore[arg-type]
    if unknown := sorted(set(raw) - known):
        raise ConfigError(f"unknown key in {where}: {', '.join(unknown)}")
    try:
        return cls(**raw)
    except TypeError as exc:
        raise ConfigError(f"{where}: {exc}") from exc


def parse(text: str) -> RunConfig:
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"not valid TOML: {exc}") from exc
    models = []
    for index, item in enumerate(raw.pop("models", [])):
        where = f"models[{index}]"
        if isinstance(item, dict) and "price" in item:
            item = {**item, "price": _build(Price, item["price"], f"{where}.price")}
        models.append(_build(ModelConfig, item, where))
    if "limits" in raw:
        raw["limits"] = _build(Limits, raw["limits"], "limits")
    if "families" in raw:
        raw["families"] = tuple(raw["families"])
    config = _build(RunConfig, {**raw, "models": tuple(models)}, "the config")
    _check(config)
    return config


def _check(config: RunConfig) -> None:
    names = [model.name for model in config.models]
    if not names or len(set(names)) != len(names):
        raise ConfigError("give at least one model, each with a different name")
    for name in [config.name, *names]:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            raise ConfigError(f"{name!r}: names may only use letters, digits, '.', '_' and '-'")
    for model in config.models:
        if model.provider not in PROVIDERS:
            raise ConfigError(f"{model.name}: provider must be one of {', '.join(PROVIDERS)}")
        if model.price is None and not model.free:
            raise ConfigError(f"{model.name}: set price, or free = true, so spending is tracked")
    if unknown := set(config.families) - set(FAMILIES):
        raise ConfigError(f"unknown families: {', '.join(sorted(unknown))}")
    for key in ("per_cell", "samples", "workers"):
        if getattr(config, key) < 1:
            raise ConfigError(f"{key} must be at least 1")
    if config.max_usd < 0:
        raise ConfigError("max_usd cannot be negative")


def load_dotenv(path: Path) -> None:
    """Read KEY=value lines. Variables that are already set win."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        key, sep, value = line.strip().removeprefix("export ").partition("=")
        if sep and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))
