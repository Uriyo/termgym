"""The event log: the one source of truth for what a run is doing.

Every view (terminal, web page, `termgym status`) is built by folding the same events into a
RunState, so views cannot disagree and a finished or crashed run can still be inspected.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TextIO

PhaseStatus = Literal["waiting", "running", "done", "skipped", "stopped", "failed"]

PHASES = {
    "preflight": "Check config, sandbox, benchmark and model access",
    "run": "Run every model on every task",
    "retry": "Repeat episodes that hit a technical error",
    "analyse": "Compute pass rates, intervals and comparisons",
    "report": "Write the report and episode pages",
}


@dataclass
class Phase:
    status: PhaseStatus = "waiting"
    detail: str = ""
    started: float | None = None
    ended: float | None = None


@dataclass
class ModelProgress:
    planned: int = 0
    finished: int = 0
    passed: int = 0
    cost: float = 0.0
    disabled: str = ""  # why no more episodes will be started


@dataclass
class ActiveEpisode:
    model: str
    task: str
    step: int = 0
    doing: str = "starting"


@dataclass
class RunState:
    name: str = ""
    demo: bool = False
    max_usd: float = 0.0
    phases: dict[str, Phase] = field(default_factory=lambda: {name: Phase() for name in PHASES})
    models: dict[str, ModelProgress] = field(default_factory=dict)
    active: dict[str, ActiveEpisode] = field(default_factory=dict)
    unresolved: dict[str, str] = field(default_factory=dict)  # episode -> last technical error
    notes: list[str] = field(default_factory=list)
    session_finished: int = 0  # episodes finished since the last start or resume
    updated: float = 0.0

    @property
    def planned(self) -> int:
        return sum(m.planned for m in self.models.values())

    @property
    def finished(self) -> int:
        return sum(m.finished for m in self.models.values())

    @property
    def cost(self) -> float:
        return sum(m.cost for m in self.models.values())

    @property
    def over(self) -> bool:
        return all(p.status not in ("waiting", "running") for p in self.phases.values()) or any(
            p.status in ("stopped", "failed") for p in self.phases.values()
        )

    def eta(self, now: float) -> float | None:
        phase = self.phases["run"]
        if phase.status != "running" or phase.started is None or self.session_finished < 3:
            return None
        rate = self.session_finished / max(now - phase.started, 0.001)
        return (self.planned - self.finished) / rate

    def apply(self, event: dict[str, Any]) -> None:
        kind = event["type"]
        self.updated = event["t"]
        if kind == "session":  # a new run, or a resumed one
            self.name, self.demo = event["name"], event["demo"]
            self.max_usd = event["max_usd"]
            self.phases = {name: Phase() for name in PHASES}
            self.active, self.notes, self.session_finished = {}, [], 0
            for name, planned in event["planned"].items():
                progress = self.models.setdefault(name, ModelProgress())
                progress.planned, progress.disabled = planned, ""
        elif kind == "phase":
            phase = self.phases[event["name"]]
            phase.status, phase.detail = event["status"], event.get("detail", "")
            if event["status"] == "running":
                phase.started = event["t"]
            else:
                phase.ended = event["t"]
        elif kind == "episode_start":
            self.active[event["id"]] = ActiveEpisode(event["model"], event["task"])
        elif kind == "step":
            if active := self.active.get(event["id"]):
                active.step, active.doing = event["step"], event["doing"]
        elif kind == "episode_end":
            self.active.pop(event["id"], None)
            self.unresolved.pop(event["id"], None)
            progress = self.models[event["model"]]
            progress.finished += 1
            progress.passed += event["passed"]
            progress.cost += event["cost"]
            self.session_finished += 1
        elif kind == "episode_error":  # no result, but any tokens used were still paid for
            self.active.pop(event["id"], None)
            self.unresolved[event["id"]] = event["error"]
            self.models[event["model"]].cost += event["cost"]
        elif kind == "episode_dropped":  # stopped on purpose, so not an error
            self.active.pop(event["id"], None)
            self.models[event["model"]].cost += event["cost"]
        elif kind == "model_disabled":
            self.models[event["model"]].disabled = event["reason"]
        elif kind == "note":
            self.notes.append(event["text"])


def read_state(path: Path) -> RunState:
    state = RunState()
    for event in read_jsonl(path):
        state.apply(event)
    return state


def read_jsonl(path: Path) -> list[Any]:
    """Skips a half-written last line, which is what a crash leaves behind."""
    if not path.exists():
        return []
    lines = path.read_text().split("\n")
    return [json.loads(line) for line in lines[:-1] if line]


def open_jsonl(path: Path) -> TextIO:
    """Open for appending, first cutting off a half-written last line."""
    if path.exists():
        raw = path.read_bytes()
        keep = raw.rfind(b"\n") + 1
        if keep != len(raw):
            with path.open("r+b") as file:
                file.truncate(keep)
    return path.open("a")


class EventLog:
    def __init__(self, path: Path) -> None:
        self._lock = threading.RLock()
        self._file = open_jsonl(path)
        self._state = read_state(path)

    def emit(self, kind: str, **data: Any) -> None:
        event = {"t": round(time.time(), 3), "type": kind, **data}
        with self._lock:
            self._file.write(json.dumps(event) + "\n")
            self._file.flush()
            self._state.apply(event)

    def view[T](self, render: Callable[[RunState], T]) -> T:
        """Read the state while no event can change it."""
        with self._lock:
            return render(self._state)

    def close(self) -> None:
        self._file.close()
