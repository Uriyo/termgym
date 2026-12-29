"""Family 1: sort top-level files into folders, by extension or by modification month."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from termgym.tasks.base import Task, TaskBuilder

_GROUPS = {
    "images": ("jpg", "png", "gif"),
    "documents": ("pdf", "docx", "md"),
    "data": ("csv", "json", "parquet"),
    "audio": ("mp3", "wav", "flac"),
}
_UNLISTED = ("log", "bak", "cfg")
_START = 1_672_531_200  # 2023-01-01 00:00:00 UTC
_DAY = 86_400


def generate(b: TaskBuilder) -> Task:
    return _by_extension(b) if b.rng.random() < 0.6 else _by_month(b)


def _name(b: TaskBuilder, index: int, ext: str) -> str:
    stem = f"{b.word()}{index}"
    if b.id.difficulty >= 2 and b.rng.random() < 0.4:
        stem = f"{b.word()} {stem}"
    if b.id.difficulty >= 3:
        stem = b.rng.choice([stem, stem, f"-{stem}", f"{stem}.v2", f"résumé {stem}"])
    if b.id.difficulty >= 2 and b.rng.random() < 0.3:
        ext = ext.upper()
    return f"{stem}.{ext}"


def _suffix(name: str) -> str:
    stem, dot, ext = name.rpartition(".")
    return f"{stem}-1{dot}{ext}"


def _bystanders(b: TaskBuilder) -> list[str]:
    """Files in places the instructions rule out. Returns the extra rules to state."""
    rules = []
    if b.id.difficulty >= 2:
        b.add(".settings.json")
        b.add(".cover.png")
        b.add(f"archive/{b.word()}.jpg")
        b.add(f"archive/{b.word()}.csv")
        rules.append(
            "Only move files that sit directly in the current directory: "
            "leave everything inside existing subfolders where it is."
        )
        rules.append("Leave hidden files (names starting with a dot) alone.")
    if b.id.difficulty >= 3:
        b.symlink("latest.csv", "archive")
        rules.append("Leave symbolic links alone.")
    return rules


def _by_extension(b: TaskBuilder) -> Task:
    folders = sorted(b.rng.sample(sorted(_GROUPS), k=min(4, b.id.difficulty + 1)))
    rules = _bystanders(b)
    collisions = 2 if b.id.difficulty >= 3 else 0
    for index in range(4 + 5 * b.id.difficulty):
        folder = folders[index % len(folders)]
        name = b.add(_name(b, index, b.rng.choice(_GROUPS[folder])))
        target = name
        if index < collisions:
            b.add(f"{folder}/{name}")
            target = _suffix(name)
        b.move(name, f"{folder}/{target}")
    for ext in _UNLISTED:
        b.add(f"{b.word()}_{ext}.{ext}")

    listing = "\n".join(
        f"- {folder}/ : {', '.join('.' + ext for ext in _GROUPS[folder])}" for folder in folders
    )
    if collisions:
        rules.append(
            "If the target folder already has a file with that name, do not overwrite it. Insert "
            "-1 before the final extension of the file you are moving (a.txt becomes a-1.txt)."
        )
    lines = [
        "Sort the files in the current directory into folders by file extension:",
        listing,
        "Extensions are case-insensitive, and only the last extension counts. Create the folders "
        "if they do not exist. Keep file names unchanged. "
        "Leave files with any other extension where they are.",
        *rules,
    ]
    mapping = {f".{ext}": folder for folder in folders for ext in _GROUPS[folder]}
    return b.build("\n".join(lines), _oracle(f"{json.dumps(mapping)}.get(p.suffix.lower())"))


def _by_month(b: TaskBuilder) -> Task:
    rules = _bystanders(b)
    ext = b.rng.choice(["log", "txt", "pdf"])
    for index in range(4 + 5 * b.id.difficulty):
        mtime = _START + b.rng.randrange(120 * b.id.difficulty * _DAY)
        name = b.add(_name(b, index, ext), mtime=mtime)
        b.move(name, f"{datetime.fromtimestamp(mtime, UTC):%Y-%m}/{name}")
    for other in _UNLISTED[1:]:
        b.add(f"{b.word()}_{other}.{other}")
    lines = [
        f"Sort the .{ext} files in the current directory into folders named after the month each "
        "file was last modified, in the form YYYY-MM (UTC), for example 2023-04/.",
        "The extension is case-insensitive. Keep file names unchanged. "
        "Leave files with any other extension where they are.",
        *rules,
    ]
    month = "time.strftime('%Y-%m', time.gmtime(p.stat().st_mtime))"
    return b.build("\n".join(lines), _oracle(f"{month} if p.suffix.lower() == '.{ext}' else None"))


def _oracle(folder_expr: str) -> str:
    return f"""python3 - <<'PY'
import pathlib, time
for p in sorted(pathlib.Path('.').iterdir()):
    if p.is_symlink() or not p.is_file() or p.name.startswith('.'):
        continue
    folder = {folder_expr}
    if folder is None:
        continue
    pathlib.Path(folder).mkdir(exist_ok=True)
    target = pathlib.Path(folder, p.name)
    if target.exists():
        target = target.with_name(target.stem + '-1' + target.suffix)
    p.rename(target)
PY"""
