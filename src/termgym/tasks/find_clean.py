"""Family 2: delete exactly the files that match a set of conditions."""

from __future__ import annotations

from termgym.tasks.base import Task, TaskBuilder

_CUTOFFS = {"2023-06-01": 1_685_577_600, "2023-09-15": 1_694_736_000, "2024-02-01": 1_706_745_600}
_DAY = 86_400
_MIN_BYTES = 1000


def generate(b: TaskBuilder) -> Task:
    level = b.id.difficulty
    ext = b.rng.choice(["tmp", "log", "bak", "cache"])
    date, cutoff = b.rng.choice(sorted(_CUTOFFS.items()))
    # Level 3 puts files hours, not days, from the cutoff.
    margin = 3600 if level >= 3 else 2 * _DAY
    dirs = ["", "src/", "build/"]
    if level >= 2:
        dirs += ["build/out put/", ".hidden/"]

    def old() -> int:
        return cutoff - margin - b.rng.randrange(90 * _DAY if b.rng.random() < 0.7 else _DAY)

    def new() -> int:
        return cutoff + margin + b.rng.randrange(90 * _DAY if b.rng.random() < 0.7 else _DAY)

    def content(big: bool) -> bytes:
        body = b.text()
        return body + b"x" * _MIN_BYTES if big else body

    for i in range(3 + 3 * level):
        path = f"{dirs[i % len(dirs)]}{b.word()}{i}.{ext}"
        b.delete(b.add(path, content(big=level >= 3), mtime=old()))
    # Near misses: each one breaks exactly one of the conditions.
    for i in range(2 + level):
        where = b.rng.choice(dirs)
        b.add(f"{where}{b.word()}_n{i}.{ext}", content(big=level >= 3), mtime=new())
        b.add(f"{where}{b.word()}_x{i}.{ext}.txt", content(big=True), mtime=old())
    b.add(f"notes_{ext}", mtime=old())
    b.add(f"src/{b.word()}.py", mtime=old())

    conditions = [f"its name ends in .{ext}", f"it was last modified before {date} 00:00 UTC"]
    find = f"find . -type f -name '*.{ext}' ! -newermt '{date} 00:00:00 UTC'"
    extra = ""
    if level >= 2:
        for i in range(2):
            b.add(f"keep/{b.word()}{i}.{ext}", content(big=True), mtime=old())
        conditions.append("it is not inside the top-level keep/ folder")
        find += " -not -path './keep/*'"
    if level >= 3:
        for i in range(3):
            b.add(f"src/{b.word()}_s{i}.{ext}", content(big=False), mtime=old())
        b.symlink(f"current.{ext}", f"src/{b.word()}.py")
        conditions.append(f"it is larger than {_MIN_BYTES} bytes")
        find += f" -size +{_MIN_BYTES}c"
        extra = " Do not delete symbolic links."
    listing = "\n".join(f"- {c}" for c in conditions)
    instruction = (
        "Clean up the current directory and all of its subfolders, including hidden ones. "
        f"Delete every regular file for which all of these are true:\n{listing}\n"
        f"Keep everything else.{extra}"
    )
    shortcut = f"find . -type f -name '*.{ext}' -delete"
    return b.build(instruction, f"{find} -delete", shortcut)
