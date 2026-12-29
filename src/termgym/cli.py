from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from termgym.agents import SCRIPTED, Episode, run_episode, validity_problem
from termgym.env import TermEnv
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
        print("\n## Oracle\n" + "\n".join(task.oracle))
    return 0


def _validate(args: argparse.Namespace) -> int:
    """Run every scripted agent on real containers and check each gets the score it should."""
    image = ensure_image()
    tasks = [
        make_task(family, level, seed)
        for family in FAMILIES
        for level in DIFFICULTIES
        for seed in range(args.seeds)
    ]

    def run(job: tuple[Task, str]) -> tuple[str, Episode]:
        task, name = job
        with TermEnv(lambda: DockerSandbox(image)) as env:
            return name, run_episode(env, SCRIPTED[name](task), task)

    jobs = [(task, name) for task in tasks for name in SCRIPTED]
    scores: dict[tuple[str, str], list[float]] = defaultdict(list)
    wrong = []
    with ThreadPoolExecutor(args.workers) as pool:
        for name, episode in pool.map(run, jobs):
            scores[name, episode.task_id.family].append(episode.final.reward)
            if problem := validity_problem(name, episode):
                wrong.append(problem)

    print(f"{'agent':<22}" + "".join(f"{family:>12}" for family in FAMILIES))
    for name in SCRIPTED:
        means = (sum(s) / len(s) for s in (scores[name, family] for family in FAMILIES))
        print(f"{name:<22}" + "".join(f"{mean:>12.3f}" for mean in means))
    print(f"\n{len(jobs)} episodes on {len(tasks)} tasks, {len(wrong)} problems")
    print("\n".join(wrong))
    return 1 if wrong else 0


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
    validate.add_argument("--workers", type=int, default=6)
    validate.set_defaults(run=_validate)

    args = parser.parse_args()
    try:
        return int(args.run(args))
    except SandboxError as exc:
        print(f"sandbox error: {exc}", file=sys.stderr)
        return 2
