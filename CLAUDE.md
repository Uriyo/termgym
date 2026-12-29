# TermGym

Verifiable RL environment and eval harness for terminal agents. `PLAN.md` has the roadmap.

- **Decision log:** record every critical design decision in `DECISIONS.md` as part of the same change, with a short reason. If a decision is reversed, mark the old entry as superseded and add a new one; do not rewrite history.
- Checks: `uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest`. Docker must be running (`colima start`), otherwise the sandbox tests are skipped.
- If any generator's output changes, bump `GENERATOR_VERSION` in `src/termgym/tasks/base.py`.
- Never run agent commands on the host, and never extract a workspace archive to the host disk.
- `Task.expected`, `Task.goals` and `Task.oracle` must never reach an agent.
