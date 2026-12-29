"""The web page. It is live while a run is going, and the final report afterwards.

Everything an agent wrote is untrusted and is escaped. The pages contain no scripts.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from html import escape

from termgym.harness.config import RunConfig
from termgym.harness.events import PHASES, RunState
from termgym.harness.metrics import ModelSummary, Rate, Summary
from termgym.harness.results import OUTCOMES, Result
from termgym.harness.terminal import duration
from termgym.tasks import DIFFICULTIES

REFRESH_SECONDS = 3

_CSS = """
:root { color-scheme: light; --page:#f6f6f4; --surface:#fff; --ink:#191919; --muted:#666;
  --line:#e3e3df; --series:#257de0; --track:#cce3fd; --good:#006c10; --bad:#b32425; }
@media (prefers-color-scheme: dark) { :root { color-scheme: dark; --page:#101010;
  --surface:#191919; --ink:#efefef; --muted:#9c9c9c; --line:#333; --series:#338ced;
  --track:#0e3d7e; --good:#0aac23; --bad:#eb6263; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--page); color:var(--ink); font:15px/1.5 system-ui,sans-serif; }
main { max-width:1180px; margin:0 auto; padding:28px 16px 64px; }
h1 { font-size:24px; margin:0; } h2 { font-size:17px; margin:0 0 4px; }
p { margin:0 0 12px; } .muted { color:var(--muted); } a { color:var(--series); }
section { background:var(--surface); border:1px solid var(--line); border-radius:8px;
  padding:16px; margin-top:16px; }
.scroll { overflow-x:auto; }
table { border-collapse:collapse; width:100%; font-variant-numeric:tabular-nums; }
th,td { text-align:right; padding:6px 10px; border-bottom:1px solid var(--line);
  white-space:nowrap; } th { font-weight:500; color:var(--muted); }
th:first-child,td:first-child,.left { text-align:left; }
.phases { display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:12px;
  list-style:none; margin:16px 0 0; padding:0; }
.phases li { background:var(--surface); border:1px solid var(--line); border-radius:8px;
  padding:12px; overflow-wrap:anywhere; }
.phases .running { border-color:var(--series); box-shadow:inset 0 3px var(--series); }
.phases .waiting { color:var(--muted); } .phases b { display:block; }
.phases small { display:block; color:var(--muted); }
.failed b span,.stopped b span,.bad { color:var(--bad); } .done b span,.good { color:var(--good); }
.meter { height:8px; border-radius:4px; background:var(--track); overflow:hidden; min-width:90px; }
.meter i { display:block; height:100%; background:var(--series); border-radius:4px; }
.interval { position:relative; height:20px; min-width:200px; background:linear-gradient(
  to right,var(--line) 1px,transparent 1px) 0 0/25% 100%; border-right:1px solid var(--line); }
.interval i { position:absolute; top:9px; height:2px; background:var(--series); }
.interval b { position:absolute; top:4px; width:12px; height:12px; margin-left:-6px;
  border-radius:50%; background:var(--series); border:2px solid var(--surface); }
.axis { display:flex; justify-content:space-between; font-size:12px; color:var(--muted);
  min-width:200px; }
.cell { background:color-mix(in srgb,var(--series) calc(var(--v)*45%),var(--surface)); }
.demo { background:#fbb315; color:#191919; border-radius:8px; padding:8px 12px; margin-top:12px; }
code,pre { font:13px/1.5 ui-monospace,Menlo,monospace; }
pre { margin:6px 0 0; padding:10px; background:var(--page); border:1px solid var(--line);
  border-radius:6px; white-space:pre-wrap; overflow-wrap:anywhere; max-height:420px;
  overflow:auto; }
summary { cursor:pointer; } details { margin-top:8px; }
.now { overflow:hidden; text-overflow:ellipsis; max-width:560px; }
"""

_MARKS = {
    "waiting": "Waiting",
    "running": "Running",
    "done": "✓ Done",
    "skipped": "Skipped",
    "stopped": "■ Stopped",
    "failed": "✗ Failed",
}


def _document(title: str, body: str, refresh: bool = False) -> str:
    # The policy blocks scripts and all network access, as a second line of defence.
    policy = "default-src 'none'; style-src 'unsafe-inline'"
    again = f'<meta http-equiv="refresh" content="{REFRESH_SECONDS}">' if refresh else ""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{policy}">{again}'
        f"<title>{escape(title)}</title><style>{_CSS}</style></head>"
        f"<body><main>{body}</main></body></html>"
    )


def _table(head: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    """Cells are HTML: escape them first. A cell may bring its own <td>.

    Columns whose heading starts with "<" hold text and are aligned to the left.
    """
    text = [cell.startswith("<") for cell in head]

    def cell(content: str, left: bool, tag: str) -> str:
        if content.startswith("<td"):
            return content
        return f"<{tag}{' class="left"' if left else ''}>{content}</{tag}>"

    top = "".join(cell(c.removeprefix("<"), t, "th") for c, t in zip(head, text, strict=True))
    body = "".join(
        "<tr>" + "".join(cell(c, t, "td") for c, t in zip(row, text, strict=True)) + "</tr>"
        for row in rows
    )
    return f'<div class="scroll"><table><tr>{top}</tr>{body}</table></div>'


def _percent(value: float) -> str:
    return f"{value:.0%}"


def _heat(value: float | None) -> str:
    if value is None:
        return '<td class="muted">n/a</td>'
    return f'<td class="cell" style="--v:{value:.3f}">{_percent(value)}</td>'


def page(
    state: RunState, config: RunConfig, summary: Summary | None, results: Sequence[Result]
) -> str:
    now = time.time()
    live = not state.over
    status = "Running" if live else "Finished"
    if any(phase.status == "failed" for phase in state.phases.values()):
        status = "Failed"
    elif state.phases["run"].status == "stopped":
        status = "Stopped early"
    parts = [
        f"<h1>{escape(state.name)}</h1>",
        f'<p class="muted">{status} · benchmark {escape(config.benchmark)} · '
        f"{state.finished} of {state.planned} episodes · "
        f"${state.cost:.2f} of ${state.max_usd:.2f} spent</p>",
    ]
    if state.demo:
        parts.append(
            '<div class="demo">Demo run: scripted agents, not real models. '
            "Scores and costs are simulated.</div>"
        )
    parts.append(_phases(state, now))
    parts.append(_progress(state))
    if live and state.active:
        parts.append(_active(state))
    if summary is not None:
        partial = "" if state.finished == state.planned else "Based on finished episodes only. "
        parts.append(_pass_rates(summary, partial))
        if summary.comparisons:
            parts.append(_comparisons(summary))
        parts.append(_breakdown(summary))
        parts.append(_outcomes(summary))
        parts.append(_flagged(results, linked=not live))
        parts.append(_episodes(results, linked=not live))
    if state.unresolved:
        parts.append(_unresolved(state))
    return _document(f"{state.name} · TermGym", "".join(parts), refresh=live)


def _phases(state: RunState, now: float) -> str:
    items = []
    for number, (name, purpose) in enumerate(PHASES.items(), 1):
        phase = state.phases[name]
        clock = ""
        if phase.started is not None:
            clock = f" · {duration((phase.ended or now) - phase.started)}"
        eta = state.eta(now) if name == "run" else None
        left = f"About {duration(eta)} left" if eta is not None else ""
        items.append(
            f'<li class="{phase.status}"><b>{number}. {name.capitalize()}</b>'
            f"<b><span>{_MARKS[phase.status]}</span>{clock}</b>"
            f"<small>{escape(phase.detail or left or purpose)}</small></li>"
        )
    return f'<ol class="phases">{"".join(items)}</ol>'


def _progress(state: RunState) -> str:
    rows = []
    for name, model in state.models.items():
        share = model.finished / max(model.planned, 1)
        passed = _percent(model.passed / model.finished) if model.finished else "n/a"
        note = f'<span class="bad">Off: {escape(model.disabled)}</span>' if model.disabled else ""
        rows.append(
            [
                escape(name),
                f'<td><div class="meter"><i style="width:{share:.1%}"></i></div></td>',
                f"{model.finished}/{model.planned}",
                passed,
                f"${model.cost:.2f}",
                f'<td class="left">{note}</td>',
            ]
        )
    head = ["Model", "<Progress", "Episodes", "Passed so far", "Cost", "<"]
    return f"<section><h2>Progress</h2>{_table(head, rows)}</section>"


def _active(state: RunState) -> str:
    rows = [
        [
            escape(e.model),
            f'<td class="left">{escape(e.task)}</td>',
            str(e.step),
            f'<td class="left now"><code>{escape(e.doing)}</code></td>',
        ]
        for e in state.active.values()
    ]
    head = ["Model", "<Task", "Step", "<Current command"]
    return f"<section><h2>Running now</h2>{_table(head, rows)}</section>"


def _interval(rate: Rate) -> str:
    label = f"{rate.value:.1%}, 95% interval {rate.low:.1%} to {rate.high:.1%}"
    return (
        f'<td><div class="interval" role="img" title="{label}" aria-label="{label}">'
        f'<i style="left:{rate.low:.1%};width:{rate.high - rate.low:.1%}"></i>'
        f'<b style="left:{rate.value:.1%}"></b></div></td>'
    )


def _pass_rates(summary: Summary, partial: str) -> str:
    k = summary.k
    head = ["Model", "<Pass rate, with 95% interval", "Pass@1", "95% interval"]
    if k > 1:
        head += [f"Pass@{k}", f"All {k} pass"]
    head += ["Mean score", "Steps", "Seconds", "Cost each"]

    def optional(rate: Rate | None) -> str:
        return _percent(rate.value) if rate else "n/a"

    rows = []
    for m in summary.models:
        r = m.pass_at_1
        row = [escape(m.model), _interval(r), _percent(r.value), f"{r.low:.0%} to {r.high:.0%}"]
        if k > 1:
            row += [optional(m.pass_at_k), optional(m.all_k)]
        row += [f"{m.score:.2f}", f"{m.steps:.1f}", f"{m.seconds:.0f}"]
        rows.append([*row, f"${m.cost / m.episodes:.4f}"])
    axis = '<td><div class="axis"><span>0%</span><span>50%</span><span>100%</span></div></td>'
    rows.append(["", axis, *[""] * (len(head) - 2)])
    text = (
        f"{partial}Pass@1 is the chance that one attempt gets everything right. "
        "Intervals come from resampling tasks."
    )
    return f'<section><h2>Pass rates</h2><p class="muted">{text}</p>{_table(head, rows)}</section>'


def _comparisons(summary: Summary) -> str:
    rows = []
    for c in summary.comparisons:
        verdict = "No clear difference"
        if c.clear:
            verdict = f"{escape(c.first if c.diff.value > 0 else c.second)} is better"
        rows.append(
            [
                f"{escape(c.first)} minus {escape(c.second)}",
                f"{100 * c.diff.value:+.0f} points",
                f"{100 * c.diff.low:+.0f} to {100 * c.diff.high:+.0f}",
                str(c.diff.tasks),
                f'<td class="left">{verdict}</td>',
            ]
        )
    head = ["Pair", "Pass@1 difference", "95% interval", "Shared tasks", "<Reading"]
    text = "Both models are compared on the same tasks. Intervals are not adjusted for many pairs."
    return f'<section><h2>Comparisons</h2><p class="muted">{text}</p>{_table(head, rows)}</section>'


def _breakdown(summary: Summary) -> str:
    names = [escape(m.model) for m in summary.models]

    def rows[K](keys: Sequence[K], get: str, label: str = "") -> list[list[str]]:
        found = []
        for key in keys:
            values = [getattr(m, get).get(key) for m in summary.models]
            if any(value is not None for value in values):
                found.append([f"{label}{escape(str(key))}", *map(_heat, values)])
        return found

    families = sorted({family for m in summary.models for family in m.by_family})
    return (
        "<section><h2>Where models pass</h2>"
        f"{_table(['Task family', *names], rows(families, 'by_family'))}<br>"
        f"{_table(['Difficulty', *names], rows(DIFFICULTIES, 'by_difficulty', 'Level '))}</section>"
    )


def _outcomes(summary: Summary) -> str:
    def cell(model: ModelSummary, key: str) -> str:
        count = model.outcomes.get(key, 0)
        share = count / model.episodes
        return f'<td class="cell" style="--v:{share:.3f}">{count}</td>' if count else "<td>0</td>"

    rows = [
        [label, *(cell(m, key) for m in summary.models)]
        for key, label in OUTCOMES.items()
        if any(m.outcomes.get(key) for m in summary.models)
    ]
    head = ["Outcome", *(escape(m.model) for m in summary.models)]
    return f"<section><h2>How episodes ended</h2>{_table(head, rows)}</section>"


def _link(result: Result, linked: bool) -> str:
    text = f"{escape(result.task)} #{result.sample + 1}"
    return f'<a href="episodes/{escape(result.id)}.html">{text}</a>' if linked else text


def _flagged(results: Sequence[Result], linked: bool) -> str:
    rows = [
        [_link(r, linked), escape(r.model), OUTCOMES[r.outcome], escape("; ".join(r.flags))]
        for r in results
        if r.flags
    ]
    text = "Commands that a person should look at. A flag is a hint and never changes a score."
    body = _table(["Episode", "<Model", "<Outcome", "<Flag"], rows) if rows else "<p>None.</p>"
    return f'<section><h2>Unusual behaviour</h2><p class="muted">{text}</p>{body}</section>'


def _episodes(results: Sequence[Result], linked: bool) -> str:
    groups: dict[str, list[Result]] = {}
    for result in results:
        groups.setdefault(result.model, []).append(result)
    parts = []
    for model, rows in groups.items():
        rows = sorted(rows, key=lambda r: (r.passed, r.task, r.sample))
        body = [
            [
                _link(r, linked),
                f'<td class="left {"good" if r.passed else "bad"}">{OUTCOMES[r.outcome]}</td>',
                f"{r.score:.2f}",
                str(r.steps),
                f"${r.cost:.4f}",
            ]
            for r in rows
        ]
        table = _table(["Episode", "<Outcome", "Score", "Steps", "Cost"], body)
        parts.append(
            f"<details><summary>{escape(model)}: {len(rows)} episodes, failures first"
            f"</summary>{table}</details>"
        )
    hint = "" if linked else " Links to each transcript appear when the run is over."
    text = f'<p class="muted">Step by step.{hint}</p>'
    return f"<section><h2>Episodes</h2>{text}{''.join(parts)}</section>"


def _unresolved(state: RunState) -> str:
    rows = [
        [escape(name), f'<td class="left now">{escape(error)}</td>']
        for name, error in state.unresolved.items()
    ]
    text = "These have no score and are left out of every number above."
    return (
        f'<section><h2>Technical errors</h2><p class="muted">{text}</p>'
        f"{_table(['Episode', '<Last error'], rows)}</section>"
    )


def episode_page(result: Result) -> str:
    """One transcript: the task, every step, and how the result was graded."""
    grade = result.grade
    verdict = "good" if result.passed else "bad"
    parts = [
        '<p><a href="../report.html">← Report</a></p>',
        f"<h1>{escape(result.task)}</h1>",
        f'<p class="muted">{escape(result.model)} · attempt {result.sample + 1} · '
        f"{result.steps} steps · {result.seconds:.0f}s · ${result.cost:.4f}</p>",
        f'<section><h2 class="{verdict}">{OUTCOMES[result.outcome]}</h2>'
        f"<p>Score {result.score:.2f}, "
        f"{grade['goals_met']} of {grade['goals_total']} goals met.</p>",
    ]
    for key, label in (
        ("unmet", "Goals not met"),
        ("damaged", "Damaged"),
        ("lost", "Content lost"),
        ("extra", "Extra files"),
    ):
        if grade[key]:
            parts.append(f"<b>{label}</b><pre>{escape(chr(10).join(grade[key]))}</pre>")
    if result.flags:
        parts.append(f"<p>Flags: {escape('; '.join(result.flags))}</p>")
    parts.append(
        f"</section><section><h2>Task</h2><pre>{escape(result.instruction)}</pre></section>"
    )
    for number, turn in enumerate(result.turns, 1):
        parts.append(f"<section><h2>Step {number}</h2>")
        if turn["note"]:
            parts.append(
                f"<details><summary>Reasoning</summary><pre>{escape(turn['note'])}</pre></details>"
            )
        if "command" in turn:
            parts.append(f"<pre>$ {escape(turn['command'])}</pre>")
        else:
            parts.append(f"<p>Submitted: {escape(turn['summary']) or '(no summary)'}</p>")
        parts.append(f"<pre>{escape(turn['output'])}</pre></section>")
    return _document(f"{result.task} · {result.model}", "".join(parts))
