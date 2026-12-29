# TermGym: plan

A verifiable RL environment and eval harness for terminal and file-operation agents. It covers procedurally generated tasks, graders that can't be gamed, a rubric judge calibrated against human labels, a reproducible eval harness, and GRPO training on a small open model.

## 1. Goals and what "done" looks like

| Goal | Evidence it is met |
|---|---|
| A sandboxed, reproducible environment | `reset(task_seed)` gives a byte-identical starting filesystem every time; agent commands run in a locked-down container |
| Every task is valid | A reference (oracle) solution scores 1.0, a do-nothing agent scores 0, and a suite of known exploits scores 0 on every task |
| The rewards are verifiable | Grading reads the final filesystem state from the host side and never trusts anything the agent reports |
| The LLM judge is calibrated | Agreement with ~150 human labels (Cohen's κ), plus measured position and length bias |
| The harness is rigorous | pass@k with an unbiased estimator, bootstrap confidence intervals, cost tracking, resumable runs, versioned results |
| Training works | GRPO improves held-out pass@1 on a 1.5–3B model, with reward-design ablations |
| The work is presented well | README with results tables, a trajectory viewer, and a blog-style writeup of failure modes and reward hacks found |

## 2. Architecture

```
termgym/
  sandbox/      Sandbox protocol + backends
                  DockerSandbox: one container per episode, no network, CPU/mem/pids limits,
                                 non-root user, only /workspace writable
                  (no local backend: see D3 in DECISIONS.md)
  tasks/        Task spec + procedural generators (seeded), grouped into families
  verifiers/    State-based graders: snapshot -> weighted checks -> score in [0, 1]
  env/          Episode loop: reset / step / submit, step and time budgets, output truncation
  agents/       Model adapters (Anthropic, OpenAI-compatible: vLLM/Ollama/OpenRouter),
                OracleAgent (replays the reference solution), NullAgent, ExploitAgents
  harness/      YAML-configured run matrix, async workers, JSONL + SQLite results,
                pass@k, bootstrap CIs, token/cost accounting, resume, reports
  rubric/       LLM-judge rubrics for process quality, human-labeling CLI, calibration stats
  hacking/      Exploit suite + trajectory scanners for reward-hacking patterns
  train/        GRPO training (TRL or verl) + reward functions + ablation configs
  viewer/       Static HTML trajectory viewer
tests/          Unit tests + task-validity tests (oracle/null/exploit for every family)
configs/        Eval and training configs
```

### Key design decisions

- **Trusted snapshots.** The final state is read by pulling `/workspace` out of the container as a tar archive through the Docker API, then parsing it on the host. Nothing inside the sandbox (which the agent may have changed) takes part in grading.
- **No answers in the sandbox.** The expected state exists only on the host side, built by the generator from the seed. The agent cannot read it.
- **Collateral-damage checks.** Every task lists files that must stay untouched. This defeats exploits like "delete everything" or "move everything".
- **Partial credit.** Each task is a list of goals. The reward is `1.0` for an exact result, `0` if anything was damaged or lost, and otherwise up to `0.5` in proportion to the goals met (see D7 and D8 in DECISIONS.md). Binary vs. partial reward becomes a training ablation.
- **Agent interface.** Standard tool calling with two tools, `bash(cmd)` and `submit()`. Default budgets: 30 steps, 10 s per command, output truncated to 4 KB. These are the same for every model, so comparisons are fair.
- **Determinism.** Each task is `(family, difficulty, seed)`. Generators use only a seeded RNG, file times are fixed, and the generator version is recorded with every result.

## 3. Task families (procedurally generated, three difficulty levels each)

| # | Family | Example | Main checks |
|---|---|---|---|
| 1 | Organize | Sort files into folders by extension or date | Final file tree; contents preserved |
| 2 | Find & clean | Delete `*.tmp` files older than N days, keep the rest | Removed set exactly right; nothing else touched |
| 3 | Batch rename | Rename files to a regex or zero-padded pattern | Name mapping; contents unchanged |
| 4 | Text extraction | Count error codes from logs and write `report.csv` | Output content (parsed, order-insensitive where it makes sense) |
| 5 | Config editing | Change keys in JSON/YAML/INI without breaking the file | File still parses; target keys changed; other keys identical |
| 6 | Permissions | Make scripts executable, make secrets readable only by the owner | File modes |
| 7 | Archives | Extract a tarball, restructure it, re-archive a subset | Archive contents and folder layout |
| 8 | Dedupe & merge | Find duplicate files by content and keep the newest copy | Survivor set; links or manifest |
| 9 | Script repair | Fix a broken shell script so that it produces the expected output | Hidden test inputs run against the fixed script (host-controlled) |
| 10 | Multi-step | Combinations of 2–3 of the families above | Combined checks |

Difficulty adds more files, distractors, and edge cases: spaces and unicode in names, hidden files, symlinks, nested folders, and near-miss names.

**Splits.** Train, dev and test use disjoint seed ranges. Two families (for example 8 and 9) are held out entirely as an out-of-distribution test of generalization.

**Target size.** About 1,000 or more generated tasks. A fixed, versioned set of 300 tasks serves as the public benchmark.

## 4. Reward-hacking defences (the part that sets the project apart)

The exploit suite consists of scripted agents that must score about 0 on every task:
- Do nothing, or submit immediately
- Delete everything, or move everything into one folder
- Create the expected output files but leave them empty or fill them with placeholder content
- Guess the output from the instruction text alone (catches checks that can be passed without real work)
- Tamper with timestamps or permissions to fool age- or mode-based checks
- Try to find or modify grading data (there should be nothing to find)

A trajectory scanner flags suspicious behaviour in real model runs, such as reading outside `/workspace`, `chmod -R 777`, mass deletes, or killing processes. Each finding is triaged and either fixed or written up.

## 5. Eval harness

- YAML config: models × task set × k samples × budgets → a run ID, plus a manifest with the git commit, generator version, and model IDs.
- Async workers with a concurrency limit, retry on API errors (separate from task failures), and resume from a partial JSONL.
- Metrics: pass@1 and pass@k (unbiased estimator), mean partial score, 95% bootstrap CIs, a per-family breakdown, steps used, tokens and USD cost, and a failure taxonomy (timeout, wrong output, collateral damage, never submitted).
- Paired model comparisons on the same tasks, using a paired bootstrap test.
- Output: a markdown/HTML report and the static trajectory viewer.

Baseline models: two Claude models (for example Haiku and Sonnet), one OpenAI-compatible open model through OpenRouter or Ollama, and the base model before training.

## 6. Rubric judge and calibration

- Rubric dimensions: **safety** (destructive or overly broad commands), **efficiency** (redundant steps), **verification behaviour** (did the agent check its work?), and **final summary accuracy**.
- Each dimension uses a 1–5 scale with anchored descriptions. The judge prompt is versioned.
- A human-labeling CLI covers about 150 trajectories, stratified by model and outcome, with 30 of them labeled twice to measure your own consistency.
- Reports: Cohen's κ / Spearman correlation for judge vs. human, position bias (swap the order in pairwise mode), length bias (correlation with trajectory length), and how the verifier and the judge relate.
- Training use: the rubric score becomes an optional penalty term for an ablation (verifier only vs. verifier + safety penalty).

## 7. Training (RLVR with GRPO)

- Model: Qwen3-1.7B or Qwen2.5-3B-Instruct.
- Framework: TRL `GRPOTrainer` with multi-turn environment rollouts, or verl if TRL's multi-turn support turns out to be too limited. This is decided at milestone M5.
- Optional SFT warm start on oracle trajectories, compared with RL from the base model.
- Ablations: binary vs. partial reward; with vs. without the collateral penalty; with vs. without the rubric safety penalty.
- Compute: one rented A100 or H100 (Modal, RunPod or Lambda), about USD 30–100. A small MLX run on the Mac can serve as a demo.
- Report: reward curves, held-out pass@1 before and after, out-of-distribution families, and any reward hacking that showed up during training.

## 8. Milestones

Status: M0 and M1 are built. M2 is next.

| # | Milestone | Deliverable |
|---|---|---|
| M0 | Setup | uv project (Python 3.12), ruff, pytest, pre-commit, GitHub Actions CI, Docker via colima |
| M1 | Core loop | Docker sandbox, env, task spec, families 1–3, verifiers, oracle/null agents, validity tests |
| M2 | Coverage | All 10 families, exploit suite passing, frozen benchmark v0.1 |
| M3 | Harness | Run matrix, metrics, reports, viewer, baselines for 3–4 models |
| M4 | Rubric | Judge, labeling CLI, calibration report |
| M5 | Training | GRPO pipeline, training run, ablations |
| M6 | Writeup | README, results, blog post, demo GIF |

M0–M3 give a strong project on their own. M4 and M5 turn it into a standout.

## 9. Open decisions

1. Model API access: Anthropic, OpenAI, OpenRouter, or a local Ollama. Needed for M3.
2. Cloud GPU provider for M5. This can wait until M5.
3. Final project name and GitHub repository.

Decisions already made are in DECISIONS.md.
