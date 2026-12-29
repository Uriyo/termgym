"""Runs an evaluation in five visible phases. Any run can be stopped and resumed."""

from __future__ import annotations

import json
import platform
import random
import shutil
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from importlib import metadata
from pathlib import Path
from typing import Any

from termgym.agents import run_episode
from termgym.agents.models import (
    ClaudeAgent,
    ModelCallFailed,
    ModelUnavailable,
    OpenAIAgent,
    check_access,
    make_client,
)
from termgym.env import Action, Bash, TermEnv
from termgym.harness import report
from termgym.harness.config import ConfigError, ModelConfig, Price, parse
from termgym.harness.demo import DemoAgent
from termgym.harness.events import EventLog, open_jsonl, read_jsonl
from termgym.harness.metrics import Summary, summarise
from termgym.harness.results import Result, Usage, episode_id, make_result
from termgym.sandbox import DockerSandbox, Sandbox, SandboxError, ensure_image
from termgym.tasks import Task
from termgym.tasks.base import GENERATOR_VERSION

_RETRY_ROUNDS = 2
# This many errors in a row, with no success in between, means the model is not worth calling.
_MAX_STREAK = 6


class Stopped(Exception):
    """The run is ending on purpose: budget spent, interrupted, or model switched off."""


class RunFailed(RuntimeError):
    """The run cannot go on. The message says why."""


@dataclass(frozen=True, slots=True)
class Job:
    model: ModelConfig
    task: Task
    sample: int

    @property
    def id(self) -> str:
        return episode_id(self.model.name, self.task, self.sample)


def cost_of(usage: Usage, price: Price) -> float:
    parts = (
        usage.input * price.input,
        usage.output * price.output,
        usage.cache_read * price.cache_read,
        usage.cache_write * price.cache_write,
    )
    return sum(parts) / 1_000_000


class Budget:
    """Spending across all threads, plus the switch that stops the run."""

    def __init__(self, limit: float, spent: float) -> None:
        self._lock = threading.Lock()
        self._limit, self._spent = limit, spent
        self.stop_reason = ""

    def spend(self, amount: float) -> None:
        with self._lock:
            self._spent += amount
            if amount > 0 and self._spent >= self._limit:
                self.stop_reason = self.stop_reason or f"budget of ${self._limit:.2f} reached"

    def stop(self, reason: str) -> None:
        self.stop_reason = self.stop_reason or reason

    def check(self) -> None:
        if self.stop_reason:
            raise Stopped(self.stop_reason)


class EpisodeMeter:
    def __init__(self, budget: Budget, price: Price) -> None:
        self._budget, self._price = budget, price
        self.usage = Usage()

    def before_call(self) -> None:
        self._budget.check()

    def add(self, usage: Usage) -> None:
        self.usage = Usage(
            self.usage.input + usage.input,
            self.usage.output + usage.output,
            self.usage.cache_read + usage.cache_read,
            self.usage.cache_write + usage.cache_write,
        )
        self._budget.spend(cost_of(usage, self._price))

    @property
    def cost(self) -> float:
        return cost_of(self.usage, self._price)


class Run:
    def __init__(
        self,
        folder: Path,
        *,
        max_usd: float | None = None,
        make_sandbox: Callable[[], Sandbox] | None = None,
        make_model_client: Callable[[ModelConfig], Any] = make_client,
    ) -> None:
        self.folder = folder
        self.config = parse((folder / "config.toml").read_text())
        if max_usd is not None:
            self.config = replace(self.config, max_usd=max_usd)
        self.log = EventLog(folder / "events.jsonl")
        self._results = [Result.from_json(raw) for raw in read_jsonl(folder / "results.jsonl")]
        self._results_file = open_jsonl(folder / "results.jsonl")
        self._lock = threading.Lock()
        self._make_sandbox = make_sandbox
        self._make_client = make_model_client
        self._clients: dict[str, Any] = {}
        self._disabled: dict[str, str] = {}
        self._streaks: Counter[str] = Counter()
        self._failed: list[Job] = []
        self._budget = Budget(self.config.max_usd, self.log.view(lambda state: state.cost))

    @property
    def report_path(self) -> Path:
        return self.folder / "report.html"

    def stop(self, reason: str) -> None:
        self._budget.stop(reason)

    # --- The phases

    def execute(self) -> Summary | None:
        """Run all phases. Raises RunFailed if the run cannot start."""
        try:
            tasks = self.config.tasks()
            per_model = len(tasks) * self.config.samples
            self.log.emit(
                "session",
                name=self.config.name,
                demo=self.config.is_demo,
                max_usd=self.config.max_usd,
                planned={model.name: per_model for model in self.config.models},
            )
            self._reconcile()
            stop_page = threading.Event()
            page = threading.Thread(target=self._keep_page_fresh, args=(stop_page,), daemon=True)
            page.start()
            try:
                return self._phases(tasks)
            finally:
                stop_page.set()
                page.join()
                self._write_page()
        finally:
            self._results_file.close()
            self.log.close()

    def _phases(self, tasks: list[Task]) -> Summary | None:
        with self._phase("preflight") as done:
            done(self._preflight(tasks))
        jobs = self._pending(tasks)
        with self._phase("run") as done:
            self._run_jobs(jobs)
            done(self._progress_line())
        with self._phase("retry") as done:
            done(self._retry())
        with self._phase("analyse") as done:
            summary = self._analyse()
            done("no finished episodes" if summary is None else "summary.json written")
        with self._phase("report") as done:
            self._write_episode_pages()
            done("report.html written")
        return summary

    @contextmanager
    def _phase(self, name: str) -> Iterator[Callable[[str], None]]:
        self.log.emit("phase", name=name, status="running")
        detail = ""

        def done(text: str) -> None:
            nonlocal detail
            detail = text

        try:
            yield done
        except Exception as exc:
            self.log.emit("phase", name=name, status="failed", detail=str(exc)[:500])
            raise
        reason = self._budget.stop_reason
        if name == "run" and reason:
            self.log.emit("phase", name=name, status="stopped", detail=f"{reason}; {detail}")
        elif name == "retry" and (reason or detail == _NOTHING_TO_RETRY):
            self.log.emit("phase", name=name, status="skipped", detail=reason or detail)
        else:
            self.log.emit("phase", name=name, status="done", detail=detail)

    def _preflight(self, tasks: list[Task]) -> str:
        if not tasks:
            raise RunFailed("the config selects no tasks")
        image = "none"
        if self._make_sandbox is None:
            image = ensure_image()
            self._make_sandbox = lambda: DockerSandbox(image)
        self._check_manifest(image)
        for model in self.config.models:
            if model.provider == "demo":
                continue
            try:
                self._clients[model.name] = client = self._make_client(model)
                check_access(client, model)
            except ModelUnavailable as exc:
                # Stop now rather than spend money on half of a comparison.
                raise RunFailed(f"{model.name}: {exc}") from exc
        names = ", ".join(model.name for model in self.config.models)
        return f"{len(tasks)} tasks x {self.config.samples} attempts x {names}"

    def _check_manifest(self, image: str) -> None:
        """Refuse to add episodes to a run that was started under different conditions."""
        path = self.folder / "manifest.json"
        fixed = {
            "benchmark": self.config.benchmark,
            "generator_version": GENERATOR_VERSION,
            "sandbox_image": image,
        }
        if path.exists():
            old = json.loads(path.read_text())
            if changed := [key for key, value in fixed.items() if old[key] != value]:
                raise RunFailed(f"cannot resume, these changed: {', '.join(changed)}")
            return
        versions = {}
        for package in ("anthropic", "openai"):
            try:
                versions[package] = metadata.version(package)
            except metadata.PackageNotFoundError:
                versions[package] = "not installed"
        manifest = {
            **fixed,
            "git_commit": _git("rev-parse", "HEAD"),
            "git_clean": _git("status", "--porcelain") == "",
            "python": platform.python_version(),
            "packages": versions,
            "limits": asdict(self.config.limits),
        }
        path.write_text(json.dumps(manifest, indent=2) + "\n")

    def _pending(self, tasks: list[Task]) -> list[Job]:
        """Jobs left to do, mixed so that an early stop still covers models and tasks evenly."""
        done = {result.id for result in self._results}
        jobs = []
        for sample in range(self.config.samples):
            order = random.Random(sample).sample(tasks, k=len(tasks))
            jobs += [Job(model, task, sample) for task in order for model in self.config.models]
        return [job for job in jobs if job.id not in done]

    def _retry(self) -> str:
        if not self._failed:
            return _NOTHING_TO_RETRY
        first = len(self._failed)
        self._streaks.clear()
        for _ in range(_RETRY_ROUNDS):
            again, self._failed = self._failed, []
            self._run_jobs(again)
        return f"{first - len(self._failed)} of {first} recovered"

    def _analyse(self) -> Summary | None:
        if not self._results:
            return None
        names = [model.name for model in self.config.models]
        summary = summarise(self._results, names, self.config.samples)
        text = json.dumps(asdict(summary), indent=2) + "\n"
        (self.folder / "summary.json").write_text(text)
        return summary

    # --- Episodes

    def _run_jobs(self, jobs: Sequence[Job]) -> None:
        with ThreadPoolExecutor(self.config.workers) as pool:
            for future in [pool.submit(self._run_job, job) for job in jobs]:
                future.result()  # surfaces bugs in the harness itself

    def _run_job(self, job: Job) -> None:
        name = job.model.name
        if self._budget.stop_reason or name in self._disabled:
            return
        meter = EpisodeMeter(self._budget, job.model.price or Price())
        started = time.monotonic()
        self.log.emit("episode_start", id=job.id, model=name, task=str(job.task.id))

        def show(step: int, action: Action) -> None:
            doing = action.command if isinstance(action, Bash) else "submitting"
            self.log.emit("step", id=job.id, step=step, doing=doing[:200])

        assert self._make_sandbox is not None
        try:
            agent = self._make_agent(job, meter)
            with TermEnv(self._make_sandbox, self.config.limits) as env:
                episode = run_episode(env, agent, job.task, show)
        except Stopped:
            self.log.emit("episode_dropped", id=job.id, model=name, cost=meter.cost)
            return
        except (SandboxError, ModelCallFailed, ModelUnavailable) as exc:
            self._on_error(job, exc, meter.cost)
            return
        result = make_result(
            task=job.task,
            model=name,
            sample=job.sample,
            episode=episode,
            agent_stop=agent.stop,
            usage=meter.usage,
            cost=meter.cost,
            seconds=time.monotonic() - started,
        )
        with self._lock:
            # The result is written before its event, so a crash can only lose the event,
            # which _reconcile then restores.
            self._results_file.write(json.dumps(result.to_json()) + "\n")
            self._results_file.flush()
            self._results.append(result)
            self._streaks[name] = 0
            self._emit_end(result)

    def _make_agent(self, job: Job, meter: EpisodeMeter) -> ClaudeAgent | OpenAIAgent | DemoAgent:
        model, limits = job.model, self.config.limits
        if model.provider == "demo":
            return DemoAgent(model, job.task, job.sample, meter)
        kind = ClaudeAgent if model.provider == "anthropic" else OpenAIAgent
        return kind(self._clients[model.name], model, meter, limits)

    def _on_error(self, job: Job, exc: Exception, cost: float) -> None:
        name = job.model.name
        error = f"{type(exc).__name__}: {exc}"[:500]
        self.log.emit("episode_error", id=job.id, model=name, error=error, cost=cost)
        with self._lock:
            self._failed.append(job)
            self._streaks[name] += 1
            hopeless = isinstance(exc, ModelUnavailable) or self._streaks[name] >= _MAX_STREAK
            if hopeless and name not in self._disabled:
                self._disabled[name] = error
                self.log.emit("model_disabled", model=name, reason=error)

    def _emit_end(self, result: Result) -> None:
        self.log.emit(
            "episode_end",
            id=result.id,
            model=result.model,
            passed=result.passed,
            outcome=result.outcome,
            cost=result.cost,
        )

    def _reconcile(self) -> None:
        """Restore events for results whose event was lost in a crash."""
        ended = {
            event["id"]
            for event in read_jsonl(self.folder / "events.jsonl")
            if event["type"] == "episode_end"
        }
        for result in self._results:
            if result.id not in ended:
                self._emit_end(result)

    def _progress_line(self) -> str:
        return self.log.view(lambda state: f"{state.finished} of {state.planned} episodes finished")

    # --- The web page

    def _snapshot(self) -> list[Result]:
        with self._lock:
            return list(self._results)

    def _write_page(self) -> None:
        results = self._snapshot()
        names = [model.name for model in self.config.models]
        summary = summarise(results, names, self.config.samples) if results else None
        html = self.log.view(lambda state: report.page(state, self.config, summary, results))
        temporary = self.report_path.with_suffix(".tmp")
        temporary.write_text(html, errors="replace")
        temporary.replace(self.report_path)  # a browser never sees a half-written page

    def _keep_page_fresh(self, stop: threading.Event) -> None:
        while not stop.is_set():
            started = time.monotonic()
            self._write_page()
            # On big runs the statistics take longer, so refresh less often.
            stop.wait(max(report.REFRESH_SECONDS, 10 * (time.monotonic() - started)))

    def _write_episode_pages(self) -> None:
        folder = self.folder / "episodes"
        folder.mkdir(exist_ok=True)
        for result in self._snapshot():
            path = folder / f"{result.id}.html"
            if not path.exists():
                path.write_text(report.episode_page(result), errors="replace")


_NOTHING_TO_RETRY = "no technical errors"


def create(config_path: Path, runs: Path) -> Path:
    """Make a folder for a new run, with its own copy of the config."""
    config = parse(config_path.read_text())
    folder = runs / f"{config.name}-{time.strftime('%Y%m%d-%H%M%S')}"
    if folder.exists():
        raise ConfigError(f"{folder} already exists; try again in a second")
    folder.mkdir(parents=True)
    shutil.copy(config_path, folder / "config.toml")
    return folder


def _git(*args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", *args], cwd=Path(__file__).parent, capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return done.stdout.strip()
