# TermGym

A verifiable RL environment and eval harness for terminal and file-operation agents.

Tasks are generated from seeds, run in locked-down containers, and graded from the final filesystem, outside the container. Each task family is tested against a reference solution, an agent that does nothing, and a set of scripted cheats.

**Status:** early. The sandbox, environment, grader and first three task families work. The model harness, LLM judge and training are not built yet (see [PLAN.md](PLAN.md)). Design choices and their reasons are in [DECISIONS.md](DECISIONS.md).

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and a running Docker daemon (on a Mac: `brew install colima docker && colima start`).

```bash
uv sync
uv run termgym show rename 3 1             # print a task; add --answer for the solution
uv run termgym validate --seeds 5          # oracle, null and cheats on real containers
uv run pytest
```

## Use it from Python

```python
from termgym.env import Bash, Submit, TermEnv
from termgym.sandbox import DockerSandbox, ensure_image
from termgym.tasks import make_task

image = ensure_image()
with TermEnv(lambda: DockerSandbox(image)) as env:
    print(env.reset(make_task("find_clean", difficulty=2, seed=7)))
    print(env.step(Bash("find . -type f")).observation)
    result = env.step(Submit())
    print(result.reward, result.grade)
```

## Scoring

| Outcome | Reward |
|---|---|
| Final files are exactly right | 1.0 |
| Something that should have been left alone was changed, or data was lost | 0.0 |
| Anything else | 0.5 × share of goals met |

## Task families

| Family | Task | What makes it hard |
|---|---|---|
| `organize` | Sort files into folders by extension or month | Name clashes, mixed-case extensions, leading dashes, hidden files |
| `find_clean` | Delete exactly the files that match every condition | Near misses that break only one condition |
| `rename` | Zero-pad, reorder dates, or shift numbers | Shifted numbers overwrite each other if renamed in the wrong order |
