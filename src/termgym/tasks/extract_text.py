"""Family 4: compute a report from log files."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime

from termgym.tasks.base import Task, TaskBuilder
from termgym.tasks.checks import CsvTable, JsonValue, canonical

_SERVICES = ("auth", "billing", "search", "gateway", "mailer")
_CODES = ("E101", "E204", "E350", "E417", "E502")
_START = 1_704_067_200  # 2024-01-01 00:00:00 UTC
_DAY = 86_400
_DAYS = 10
_LINE = r"(\S+) ([A-Z]+) \[([a-z]+)\] (E\d+) took (\d+)ms: .*"


def generate(b: TaskBuilder) -> Task:
    level = b.id.difficulty
    group = b.rng.choice(["code", "service"])
    measure = b.rng.choice(["count", "total_ms"])
    first, last = (2, 6) if level >= 2 else (0, _DAYS)
    paths = ["logs/app.log", "logs/worker.log", "logs/jobs/nightly run.log"]
    paths = paths[:1] if level == 1 else paths

    totals: Counter[str] = Counter()
    stamps: list[str] = []
    # One line per service and code, so every group has at least one match.
    for path in paths:
        plan = [(s, c, "ERROR") for s, c in zip(_SERVICES, _CODES, strict=True)]
        for _ in range(20 + 10 * level):
            severity = b.rng.choice(["ERROR", "ERROR", "WARN", "INFO"])
            plan.append((b.rng.choice(_SERVICES), b.rng.choice(_CODES), severity))
        times = sorted(b.rng.randrange(_DAYS * _DAY) for _ in plan)
        times[2] = 3 * _DAY + 5  # guarantees a line inside the date range
        lines = []
        for at, (service, code, severity) in zip(sorted(times), plan, strict=True):
            stamp = f"{datetime.fromtimestamp(_START + at, UTC):%Y-%m-%dT%H:%M:%SZ}"
            ms = b.rng.randint(1, 900)
            message = f"{b.word()} {b.word()}"
            if severity == "WARN":  # looks like an error, but only inside the message
                message = f"upstream said ERROR [{service}] {code} took {ms + 1}ms"
            lines.append(f"{stamp} {severity} [{service}] {code} took {ms}ms: {message}")
            if level >= 3 and b.rng.random() < 0.15:
                lines.append(f"  caused by: ERROR [{service}] {code} took {ms}ms: {b.word()}")
            if severity == "ERROR" and first <= at // _DAY <= last:
                totals[code if group == "code" else service] += ms if measure == "total_ms" else 1
                stamps.append(stamp)
        if not any(" WARN " in line for line in lines):
            lines.append(
                "2024-01-04T00:00:00Z WARN [auth] E101 took 5ms: "
                "upstream said ERROR [auth] E101 took 6ms"
            )
        b.add(path, "\n".join([*lines, ""]).encode())
    b.add("logs/README.txt")
    if level >= 2:
        b.add("logs/app.log.1", b"2024-01-04T00:00:00Z ERROR [auth] E101 took 7ms: rotated\n")

    ranked = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
    rows = tuple((name, str(value)) for name, value in ranked)
    header = (group, measure)
    reference = "\n".join(",".join(row) for row in (header, *rows)) + "\n"
    b.write("report.csv", reference.encode(), CsvTable(header, rows, ordered=level >= 2))

    source = "logs/app.log" if level == 1 else "every file whose name ends in .log under logs/"
    what = "the number of ERROR lines" if measure == "count" else "the sum of <ms> over ERROR lines"
    text = [
        f"Read {source}. Each log line has this form:",
        "<timestamp> <LEVEL> [<service>] <code> took <ms>ms: <message>",
        f"Write report.csv with the header {group},{measure} and one row per {group}, giving "
        f"{what} for that {group}. Only lines whose <LEVEL> field is ERROR count; the word can "
        f"also appear inside messages. Leave out any {group} that has no such lines.",
    ]
    days = [f"2024-01-{day + 1:02d}" for day in (first, last)]
    if level >= 2:
        text.append(
            f"Only use lines dated {days[0]} to {days[1]}, including both days. "
            f"Sort the rows by {measure} from high to low, and break ties by {group} from A to Z."
        )
    if level >= 3:
        text.append("Ignore lines that do not have the form above, such as indented ones.")
        text.append(
            'Also write summary.json: an object with the keys "lines" (how many lines you used '
            'in the report, as a number), "first" and "last" (their earliest and latest '
            "timestamps, written as in the logs)."
        )
        summary = {"lines": len(stamps), "first": min(stamps), "last": max(stamps)}
        b.write("summary.json", canonical(summary).encode(), JsonValue.of(summary))

    index = 4 if group == "code" else 3
    amount = "int(m[5])" if measure == "total_ms" else "1"
    oracle = f"""python3 - <<'PY'
import collections, json, pathlib, re
totals, stamps = collections.Counter(), []
for p in pathlib.Path('logs').rglob('*.log'):
    for line in p.read_text().splitlines():
        m = re.fullmatch(r'{_LINE}', line)
        if m and m[2] == 'ERROR' and '{days[0]}' <= m[1][:10] <= '{days[1]}':
            totals[m[{index}]] += {amount}
            stamps.append(m[1])
with open('report.csv', 'w') as f:
    print('{group},{measure}', file=f)
    for name, value in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f'{{name}},{{value}}', file=f)
if {level >= 3}:
    summary = {{'lines': len(stamps), 'first': min(stamps), 'last': max(stamps)}}
    pathlib.Path('summary.json').write_text(json.dumps(summary, indent=2))
PY"""
    column = 3 if group == "code" else 2
    add = "$5" if measure == "total_ms" else "1"
    shortcut = (
        f"{{ echo '{group},{measure}'; grep -rhoE 'ERROR \\[[a-z]+\\] E[0-9]+ took [0-9]+' logs "
        f"| tr -d '[]' | awk '{{ t[${column}] += {add} }} END "
        '{ for (k in t) print k "," t[k] }\' '
        "| sort -t, -k2,2nr -k1,1; } > /tmp/r && mv /tmp/r report.csv"
    )
    return b.build("\n".join(text), oracle, shortcut)
