# TermGym

A verifiable RL environment and eval harness for terminal and file-operation agents.

Tasks are generated from seeds, run in locked-down containers, and graded from the final filesystem, outside the container. Each task family is tested against a reference solution, an agent that does nothing, and a set of scripted cheats.

**Status:** early. The sandbox, environment, grader, all ten task families, a frozen 300-task benchmark and the eval harness work. No results for real models are published yet. The LLM judge and training are not built (see [PLAN.md](PLAN.md)). Design choices and their reasons are in [DECISIONS.md](DECISIONS.md).

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and a running Docker daemon (on a Mac: `brew install colima docker && colima start`).

```bash
uv sync
uv run termgym show rename 3 1             # print a task; add --answer for the solution
uv run termgym validate --seeds 5          # oracle, null and cheats on real containers
uv run termgym validate --benchmark v0.1   # the same, on all 300 benchmark tasks (several minutes)
uv run pytest -n 4
```

## Evaluate models

Try it for free first. Scripted agents stand in for models:

```bash
uv sync --extra harness
uv run termgym eval configs/demo.toml --open
```

For real Claude models, sign in and run the small config (60 episodes, stops at $3):

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
uv run termgym eval configs/smoke.toml --open
```

Keys can also go in a `.env` file, which git ignores. `configs/smoke.toml` shows how to add OpenRouter, Ollama or any other server with an OpenAI-style API. `configs/baseline.toml` is the full benchmark.

### See what is going on

Every run moves through five phases: **preflight → run → retry → analyse → report**. There are three ways to follow it:

| Where | What you see |
|---|---|
| The terminal | Phase checklist, progress and pass rate for each model, spending, time left, current commands |
| `report.html` in the run folder (`--open`) | The same, plus results so far. Reloads itself, then becomes the final report |
| `termgym status` (`--follow`) | The same checklist from another terminal, also for old runs |

Press Ctrl-C to stop cleanly, and continue with `termgym eval --resume runs/<run>`. A run also stops when it reaches `max_usd`.

The final report has pass rates with 95% intervals, model comparisons, results by family and difficulty, how episodes failed, unusual behaviour, and a step-by-step transcript of every episode.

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

Each has three difficulty levels.

| Family | Task | What makes it hard |
|---|---|---|
| `organize` | Sort files into folders by extension or month | Name clashes, mixed-case extensions, leading dashes, hidden files |
| `find_clean` | Delete exactly the files that match every condition | Near misses that break only one condition |
| `rename` | Zero-pad, reorder dates, or shift numbers | Shifted numbers overwrite each other if renamed in the wrong order |
| `extract_text` | Turn logs into a CSV report and a JSON summary | "ERROR" also appears inside messages; date ranges; malformed lines |
| `edit_config` | Change, add and remove keys in JSON, INI or TOML | The same key names appear in every section |
| `permissions` | Set file modes by rule | Scripts are identified by content, not name; first matching rule wins |
| `archives` | Extract, pack and convert zip and tar.gz | Filters, and paths inside the archive |
| `dedupe` (held out) | Keep the right copy of identical files | Same-size files that differ; exceptions to the age rule |
| `repair_script` (held out) | Fix a buggy shell script | Tested on hidden inputs, not just the example |
| `multi_step` | Up to six dependent steps | Later steps build on earlier ones |

## Splits and benchmark

Training, dev and test use separate seed ranges. The held-out families are never used for training, so they measure transfer to new kinds of work.

`termgym.benchmark.load("v0.1")` returns 300 test tasks (10 families × 3 levels × 10 seeds). Every task is checked against a stored digest, so the benchmark cannot change unnoticed.

## How tasks are validated

| Scripted agent | Must score |
|---|---|
| Reference solution | 1.0 |
| Does nothing | 0 |
| Eight cheats: delete, move, empty or `chmod` everything, or create empty, placeholder, copied or symlinked outputs | 0 |
| Lazy shortcut that skips the tricky rule | Must not pass |
