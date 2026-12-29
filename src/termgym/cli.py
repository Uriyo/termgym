from __future__ import annotations

import argparse
import signal
import sys
import time
import webbrowser
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from termgym import benchmark
from termgym.agents import SCRIPTED, Episode, ScriptedAgent, run_episode, validity_problem
from termgym.benchmark import BenchmarkMismatch
from termgym.env import TermEnv
from termgym.harness.config import ConfigError, load_dotenv
from termgym.harness.events import read_state
from termgym.harness.runner import Run, RunFailed, create
from termgym.harness.terminal import LiveView, live, render
from termgym.sandbox import DockerSandbox, SandboxError, ensure_image
from termgym.tasks import DIFFICULTIES, FAMILIES, Task, make_task


def _show(args: argparse.Namespace) -> int:
    task = make_task(args.family, args.difficulty, args.seed)
    print(f"# {task.id}\n\n{task.instruction}\n\n## Starting files")
    for path, entry in task.initial.items():
        mark = " " if path in task.protected else "*"
        print(
            f"  {mark} {path}" + (f" -> {entry.data.decode()}" if entry.kind == "symlink" else "")
        )
    if args.answer:
        print("\n## Goals\n" + "\n".join(f"  {goal.name}" for goal in task.goals))
        print("\n## Oracle\n" + task.oracle)
    return 0


def _validate(args: argparse.Namespace) -> int:
    """Run every scripted agent on real containers and check each gets the score it should."""
    image = ensure_image()
    if args.benchmark:
        tasks = benchmark.load(args.benchmark)
    else:
        tasks = [
            make_task(family, level, seed)
            for family in args.families
            for level in DIFFICULTIES
            for seed in range(args.seeds)
        ]
    jobs = [
        (task, name, agent)
        for task in tasks
        for name in args.agents
        if (agent := SCRIPTED[name](task)) is not None
    ]

    def run(job: tuple[Task, str, ScriptedAgent]) -> tuple[str, Episode]:
        task, name, agent = job
        with TermEnv(lambda: DockerSandbox(image)) as env:
            return name, run_episode(env, agent, task)

    scores: dict[tuple[str, str], list[float]] = defaultdict(list)
    wrong = []
    with ThreadPoolExecutor(args.workers) as pool:
        for name, episode in pool.map(run, jobs):
            scores[name, episode.task_id.family].append(episode.final.reward)
            if problem := validity_problem(name, episode):
                wrong.append(problem)

    print(f"{'mean score':<20}" + "".join(f"{name:>8}" for name in _short(args.agents)))
    for family in FAMILIES:
        cells = [scores.get((name, family)) for name in args.agents]
        if any(cells):
            text = "".join(f"{sum(c) / len(c):>8.2f}" if c else f"{'-':>8}" for c in cells)
            print(f"{family:<20}{text}")
    print(f"\n{len(jobs)} episodes on {len(tasks)} tasks, {len(wrong)} problems")
    print("\n".join(wrong))
    return 1 if wrong else 0


def _short(names: list[str]) -> list[str]:
    return [name.split("_")[0][:7] for name in names]


def _freeze(args: argparse.Namespace) -> int:
    path = Path(__file__).parent / "benchmarks" / f"{args.version}.json"
    if path.exists():
        print(f"{path} already exists; frozen benchmarks are never changed", file=sys.stderr)
        return 1
    path.parent.mkdir(exist_ok=True)
    path.write_text(benchmark.freeze(args.version))
    print(f"wrote {path}")
    return 0


def _eval(args: argparse.Namespace) -> int:
    load_dotenv(Path(".env"))
    folder = args.resume or create(args.config, args.runs)
    run = Run(folder, max_usd=args.max_usd)
    print(f"Live page: {run.report_path.resolve().as_uri()}")
    print("Press Ctrl-C once to stop cleanly.\n")

    def interrupt(*_: object) -> None:
        run.stop("stopped by you")
        signal.signal(signal.SIGINT, signal.default_int_handler)  # a second Ctrl-C quits hard

    signal.signal(signal.SIGINT, interrupt)
    if args.open:
        page = run.report_path
        page.write_text('<meta http-equiv="refresh" content="1">Starting…')
        webbrowser.open(page.resolve().as_uri())
    try:
        with live(run.log):
            summary = run.execute()
    except (RunFailed, SandboxError) as exc:
        print(f"\nThe run could not go on: {exc}", file=sys.stderr)
        print(f"Once fixed: termgym eval --resume {folder}", file=sys.stderr)
        return 2
    print()
    for model in summary.models if summary else ():
        r = model.pass_at_1
        print(
            f"{model.model}: {r.value:.0%} pass@1 "
            f"(95% interval {r.low:.0%} to {r.high:.0%}, {r.tasks} tasks), ${model.cost:.2f}"
        )
    print(f"\nReport: {run.report_path.resolve().as_uri()}")
    state = read_state(folder / "events.jsonl")
    if state.finished < state.planned:
        print(f"{state.planned - state.finished} episodes are missing. To continue:")
        print(f"  termgym eval --resume {folder}  (add --max-usd to raise the budget)")
        return 3
    return 0


def _status(args: argparse.Namespace) -> int:
    folder = args.run_folder
    if folder is None:
        logs = sorted(args.runs.glob("*/events.jsonl"), key=lambda path: path.stat().st_mtime)
        if not logs:
            print(f"no runs in {args.runs}", file=sys.stderr)
            return 1
        folder = logs[-1].parent
    path = folder / "events.jsonl"
    if not path.exists():
        print(f"{folder} is not a run", file=sys.stderr)
        return 1

    def lines() -> list[str]:
        return render(read_state(path), time.time())

    if not args.follow:
        print("\n".join(lines()))
        return 0
    try:
        with LiveView(lines):
            while not read_state(path).over:
                time.sleep(1)
    except KeyboardInterrupt:
        pass
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="termgym")
    commands = parser.add_subparsers(required=True)

    show = commands.add_parser("show", help="print one generated task")
    show.add_argument("family", choices=FAMILIES)
    show.add_argument("difficulty", type=int, choices=DIFFICULTIES)
    show.add_argument("seed", type=int)
    show.add_argument("--answer", action="store_true", help="also print the goals and the oracle")
    show.set_defaults(run=_show)

    validate = commands.add_parser("validate", help="check oracle, null and exploit scores")
    validate.add_argument("--seeds", type=int, default=5, help="seeds per family and difficulty")
    validate.add_argument("--benchmark", metavar="VERSION", help="use a frozen set instead")
    validate.add_argument("--families", nargs="+", choices=FAMILIES, default=list(FAMILIES))
    validate.add_argument("--agents", nargs="+", choices=SCRIPTED, default=list(SCRIPTED))
    validate.add_argument("--workers", type=int, default=6)
    validate.set_defaults(run=_validate)

    freeze = commands.add_parser("freeze", help="write a new frozen benchmark version")
    freeze.add_argument("version")
    freeze.set_defaults(run=_freeze)

    runs = argparse.ArgumentParser(add_help=False)
    runs.add_argument("--runs", type=Path, default=Path("runs"), help="folder that holds runs")

    evaluate = commands.add_parser("eval", parents=[runs], help="run models and report results")
    source = evaluate.add_mutually_exclusive_group(required=True)
    source.add_argument("config", type=Path, nargs="?", help="a config such as configs/demo.toml")
    source.add_argument("--resume", type=Path, metavar="RUN", help="continue a stopped run")
    evaluate.add_argument("--max-usd", type=float, help="override the budget in the config")
    evaluate.add_argument("--open", action="store_true", help="open the live page in a browser")
    evaluate.set_defaults(run=_eval)

    status = commands.add_parser("status", parents=[runs], help="show the phases of a run")
    status.add_argument("run_folder", type=Path, nargs="?", help="default: the latest run")
    status.add_argument("--follow", action="store_true", help="keep updating until it ends")
    status.set_defaults(run=_status)

    args = parser.parse_args()
    try:
        return int(args.run(args))
    except SandboxError as exc:
        print(f"sandbox error: {exc}", file=sys.stderr)
        return 2
    except (ConfigError, BenchmarkMismatch, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
