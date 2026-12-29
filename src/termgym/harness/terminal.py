"""The terminal view: a phase checklist, progress for each model, and what is running now."""

from __future__ import annotations

import shutil
import sys
import threading
import time
from collections.abc import Callable
from typing import TextIO

from termgym.harness.events import PHASES, EventLog, Phase, RunState

_MARKS = {
    "waiting": "·",
    "running": "▶",
    "done": "✓",
    "skipped": "-",
    "stopped": "■",
    "failed": "✗",
}
_BAR = 24
_SHOWN = 4


def duration(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def printable(text: str) -> str:
    """Agents choose this text, so escape codes that could control the terminal are removed."""
    return "".join(c if c.isprintable() else " " for c in text)


def _elapsed(phase: Phase, now: float) -> str:
    return "" if phase.started is None else duration((phase.ended or now) - phase.started)


def render(state: RunState, now: float) -> list[str]:
    title = f"TermGym · {state.name}" + (" · DEMO (scripted agents, no models)" * state.demo)
    lines = [title, ""]
    for number, (name, purpose) in enumerate(PHASES.items(), 1):
        phase = state.phases[name]
        detail = purpose if phase.status == "waiting" else phase.detail or purpose
        if name == "run" and phase.status == "running":
            share = state.finished / max(state.planned, 1)
            filled = int(share * _BAR)
            eta = state.eta(now)
            left = f", about {duration(eta)} left" if eta is not None else ""
            detail = f"{'█' * filled}{'░' * (_BAR - filled)} {state.finished}/{state.planned}{left}"
        clock = _elapsed(phase, now)
        lines.append(f" {_MARKS[phase.status]} {number} {name:<10}{clock:>8}  {printable(detail)}")
        if name == "run" and phase.status != "waiting":
            width = max(map(len, state.models), default=0)
            for model, progress in state.models.items():
                share = progress.passed / progress.finished if progress.finished else 0.0
                rate = f"{share:>4.0%} passed" if progress.finished else "  no results yet"
                off = f"  OFF: {printable(progress.disabled)}" if progress.disabled else ""
                count = f"{progress.finished}/{progress.planned}"
                lines.append(
                    f"       {model:<{width}}  {count:>9}  {rate}  ${progress.cost:.2f}{off}"
                )
    lines.append("")
    lines.append(
        f" Spent ${state.cost:.2f} of ${state.max_usd:.2f}"
        f" · technical errors not yet resolved: {len(state.unresolved)}"
    )
    for episode in list(state.active.values())[:_SHOWN]:
        lines.append(
            f"   {episode.model} {episode.task} step {episode.step}: {printable(episode.doing)}"
        )
    if len(state.active) > _SHOWN:
        lines.append(f"   … and {len(state.active) - _SHOWN} more")
    return lines


class LiveView:
    """Redraws in place on a terminal. In a log file or CI it prints a line when things change."""

    def __init__(self, read: Callable[[], list[str]], out: TextIO = sys.stdout) -> None:
        self._read, self._out = read, out
        self._tty = out.isatty()
        self._drawn = 0
        self._last: list[str] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def __enter__(self) -> LiveView:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()
        self.draw()

    def _loop(self) -> None:
        while not self._stop.wait(0.25 if self._tty else 15):
            self.draw()

    def draw(self) -> None:
        lines = self._read()
        if not self._tty:
            fresh = [line for line in lines if line and line not in self._last]
            self._last = lines
            self._out.write("".join(f"{line}\n" for line in fresh))
            self._out.flush()
            return
        size = shutil.get_terminal_size()
        lines = [line[: size.columns - 1] for line in lines[: size.lines - 1]]
        up = f"\x1b[{self._drawn}A" if self._drawn else ""
        body = "".join(f"\x1b[2K{line}\n" for line in lines)
        self._out.write(f"{up}{body}\x1b[J")
        self._out.flush()
        self._drawn = len(lines)


def live(log: EventLog) -> LiveView:
    return LiveView(lambda: log.view(lambda state: render(state, time.time())))
