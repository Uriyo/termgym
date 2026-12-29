"""Family 5: change some keys in a config file and leave all the others alone."""

from __future__ import annotations

import json

from termgym.snapshot import Entry
from termgym.tasks.base import Task, TaskBuilder
from termgym.tasks.checks import Check, ConfigFormat, ConfigKey, OtherConfigKeys, load_config
from termgym.tasks.checks import canonical as canon

Value = int | bool | str
Config = dict[str, dict[str, Value]]

_SECTIONS = ("server", "database", "cache", "logging", "worker")
_FORMATS: tuple[ConfigFormat, ...] = ("json", "ini", "toml")


def _config(b: TaskBuilder) -> Config:
    """Every section has the same keys, so a careless search and replace hits the wrong one."""
    config: Config = {}
    for section in b.rng.sample(_SECTIONS, k=2 + b.id.difficulty):
        config[section] = {
            "host": f"{b.word()}.internal",
            "port": b.rng.randint(1000, 4999),
            "enabled": b.rng.random() < 0.5,
            "timeout": b.rng.randint(1, 60),
            "label": f"{b.word()} {b.word()}",
        }
    return config


def _new_value(b: TaskBuilder, key: str, old: Value) -> Value:
    if isinstance(old, bool):
        return not old
    if key == "port":
        return b.rng.randint(5000, 9999)
    if key == "timeout":
        return b.rng.randint(100, 900)
    return f"{b.word()}-{b.rng.randint(100, 999)}"


def _scalar(fmt: ConfigFormat, value: Value) -> str:
    return str(value).lower() if fmt == "ini" and isinstance(value, bool) else str(value)


def _render(fmt: ConfigFormat, config: Config) -> bytes:
    if fmt == "json":
        return (json.dumps(config, indent=2) + "\n").encode()
    lines = ["# Managed by the platform team", ""]
    for section, values in config.items():
        lines.append(f"[{section}]")
        for key, value in values.items():
            lines.append(f"{key} = {_scalar(fmt, value) if fmt == 'ini' else json.dumps(value)}")
        lines.append("")
    return "\n".join(lines).encode()


def generate(b: TaskBuilder) -> Task:
    level = b.id.difficulty
    fmt = b.rng.choice(_FORMATS)
    path = f"config/production.{fmt}"
    old = _config(b)
    new: Config = {section: dict(values) for section, values in old.items()}
    b.add(path, _render(fmt, old))
    b.add(f"config/staging.{fmt}", _render(fmt, _config(b)))
    b.add("config/README.md")

    def shown(value: Value) -> str:
        if fmt == "ini":
            return _scalar(fmt, value)
        kind = "text" if isinstance(value, str) else type(value).__name__
        return f"{json.dumps(value)} ({ {'int': 'number', 'bool': 'boolean'}.get(kind, kind) })"

    changes: list[str] = []
    ops: list[tuple[str, str, Value | None]] = []
    slots = [(s, k) for s in old for k in ("host", "port", "enabled", "timeout")]
    if level >= 3:  # a rule to apply, rather than a list of values
        for section, values in old.items():
            if not values["enabled"]:
                ops.append((section, "timeout", 0))
        slots = [(s, k) for s, k in slots if k not in ("enabled", "timeout")]
        changes.append(
            "In every section where enabled is false, set timeout to 0"
            + ("" if fmt == "ini" else " (number)")
            + "."
        )
    for section, key in b.rng.sample(slots, k=2 + level // 2):
        value = _new_value(b, key, old[section][key])
        ops.append((section, key, value))
        changes.append(f"In section {section}, set {key} to {shown(value)}.")
    if level >= 2:
        section, value = b.rng.choice(sorted(old)), b.rng.randint(2, 9)
        ops.append((section, "retries", value))
        changes.append(f"In section {section}, add the key retries with the value {shown(value)}.")
        section = b.rng.choice(sorted(old))
        ops.append((section, "label", None))
        changes.append(f"In section {section}, remove the key label.")

    for section, key, change in ops:
        if change is None:
            del new[section][key]
        else:
            new[section][key] = change
    reference = _render(fmt, new)
    before, after = (load_config(fmt, Entry(data=d)) for d in (_render(fmt, old), reference))
    touched = tuple(sorted((section, key) for section, key, _ in ops))
    goals: dict[str, Check] = {
        f"{path}: {section}.{key}": ConfigKey(fmt, (section, key), after.get((section, key)))
        for section, key, _ in ops
    }
    rest = tuple(sorted((k, v) for k, v in before.items() if k not in touched))
    b.edit(path, reference, goals, OtherConfigKeys(fmt, touched, rest))

    listing = "\n".join(f"- {change}" for change in changes)
    instruction = (
        f"Update {path} as follows:\n{listing}\n"
        "Section and key names repeat across sections and files, so change only the ones listed. "
        f"The file must stay valid {fmt.upper()}. Its formatting and comments do not matter."
    )
    section, key, change = ops[-1] if level == 1 else ops[len(ops) - 3]
    text = json.dumps(change) if fmt != "ini" else _scalar(fmt, 0 if change is None else change)
    pattern = (
        f's/^( *"{key}": )[^,]*/\\1{text}/' if fmt == "json" else f"s/^{key} = .*/{key} = {text}/"
    )
    return b.build(instruction, _oracle(fmt, path, ops), f"sed -i -E '{pattern}' {path}")


def _oracle(fmt: ConfigFormat, path: str, ops: list[tuple[str, str, Value | None]]) -> str:
    encoded = [
        (s, k, None if v is None else _scalar(fmt, v) if fmt == "ini" else canon(v))
        for s, k, v in ops
        if not (k == "timeout" and v == 0)
    ]
    rule = any(k == "timeout" and v == 0 for _, k, v in ops)
    return f"""python3 - <<'PY'
import json, pathlib
path, ops = pathlib.Path({path!r}), {encoded!r}
if {fmt == "json"}:
    doc = json.loads(path.read_text())
    ops = [(s, k, None if v is None else json.loads(v)) for s, k, v in ops]
    off = [s for s in doc if doc[s]['enabled'] is False]
else:
    doc, section = {{}}, None
    for line in path.read_text().splitlines():
        if line.startswith('['):
            section = doc.setdefault(line[1:-1], {{}})
        elif ' = ' in line:
            key, value = line.split(' = ', 1)
            section[key] = value
    off = [s for s in doc if doc[s]['enabled'] == 'false']
for s in off if {rule} else []:
    doc[s]['timeout'] = 0
for s, k, v in ops:
    if v is None:
        del doc[s][k]
    else:
        doc[s][k] = v
if {fmt == "json"}:
    path.write_text(json.dumps(doc))
else:
    path.write_text(''.join(
        f'[{{s}}]\\n' + ''.join(f'{{k}} = {{v}}\\n' for k, v in body.items())
        for s, body in doc.items()
    ))
PY"""
