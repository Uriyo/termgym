"""Family 8: find files with identical content and keep the right copy. Held out of training."""

from __future__ import annotations

from termgym.tasks.base import Task, TaskBuilder

_BASE = 1_672_531_200  # 2023-01-01 00:00:00 UTC
_HOUR = 3600


def generate(b: TaskBuilder) -> Task:
    level = b.id.difficulty
    newest = b.rng.random() < 0.5
    dirs = ["", "photos/", "backup/"] + (["backup/old phone/", ".trash/"] if level >= 2 else [])
    serial = 0

    def name(where: str) -> str:
        nonlocal serial
        serial += 1
        return f"{where}{b.word()}{serial}.{b.rng.choice(['jpg', 'txt', 'dat'])}"

    for group in range(2 + 2 * level):
        content = b.text()
        copies = [name(b.rng.choice(dirs)) for _ in range(b.rng.randint(2, 2 + level))]
        hours = b.rng.sample(range(5000), k=len(copies))
        # At level 2 and up, some groups have a copy that wins whatever its age.
        favoured = level >= 2 and group % 2 == 0
        if favoured:
            copies.append(name("originals/"))
            hours.append(2500)
        for path, hour in zip(copies, hours, strict=True):
            b.add(path, content, mtime=_BASE + hour * _HOUR)
        order = sorted(zip(hours, copies, strict=True), reverse=newest)
        keep = copies[-1] if favoured else order[0][1]
        for path in copies:
            if path != keep:
                if level >= 3:
                    b.link(path, keep)
                else:
                    b.delete(path)
    # Near misses: same size and first line, but different content.
    for _ in range(1 + level):
        body = b.text()
        where = b.rng.choice(dirs)
        b.add(name(where), body + b"version A\n", mtime=_BASE)
        b.add(name(where), body + b"version B\n", mtime=_BASE + _HOUR)
    b.add("README.md")

    age = "newest" if newest else "oldest"
    action = (
        "replace every other copy with a symbolic link (same path as before) to the kept file"
        if level >= 3
        else "delete the other copies"
    )
    scope = " and hidden folders" if level >= 2 else ""
    text = [
        f"Find files with identical contents in the current directory and all subfolders{scope}. "
        "File names say nothing about whether two files are the same.",
        f"For each set of identical files, keep the {age} one (by modification time) "
        f"and {action}. The kept file stays where it is.",
    ]
    if level >= 2:
        text.append(
            "Exception: if a set has a copy inside originals/, keep that copy instead, "
            "whatever its age. No set has more than one copy there."
        )
    oracle = _script("p.read_bytes()", newest, link=level >= 3)
    shortcut = _script("p.stat().st_size", newest, link=level >= 3)
    return b.build("\n".join(text), oracle, shortcut)


def _script(key: str, newest: bool, link: bool) -> str:
    return f"""python3 - <<'PY'
import collections, os, pathlib
groups = collections.defaultdict(list)
for p in pathlib.Path('.').rglob('*'):
    if p.is_file() and not p.is_symlink():
        groups[{key}].append(p)
for paths in groups.values():
    paths.sort(key=lambda p: p.stat().st_mtime, reverse={newest})
    paths.sort(key=lambda p: p.parts[0] != 'originals')
    for p in paths[1:]:
        p.unlink()
        if {link}:
            p.symlink_to(os.path.relpath(paths[0], p.parent))
PY"""
