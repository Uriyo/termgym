"""Family 6: set file permissions by rule."""

from __future__ import annotations

from termgym.tasks.base import Task, TaskBuilder

_MODES = (0o644, 0o640, 0o600)
_LOOSE = (0o666, 0o664, 0o646, 0o777, 0o775)


def generate(b: TaskBuilder) -> Task:
    level = b.id.difficulty
    dirs = ["", "bin/", "app/tools/"][: 1 + level]
    if level >= 2:
        dirs.append("app/my files/")

    def put(path: str, want: int | None, data: bytes | None = None) -> None:
        """Add a file that must end up with mode `want`, or stay as it is if None."""
        mode = b.rng.choice(_MODES)
        if want is not None and mode == want:
            mode = 0o640
        b.add(path, data, mode=mode)
        if want is not None:
            b.chmod(path, want)

    def script() -> bytes:
        shell = b.rng.choice(["/bin/sh", "/usr/bin/env bash", "/usr/bin/env python3"])
        return f"#!{shell}\n".encode() + b.text()

    for i, where in enumerate(dirs):
        for j in range(1 + level):
            put(f"{where}{b.word()}{i}{j}.sh", 0o755, script())
        put(f"{where}{b.word()}{i}.sh.txt", None)
        put(f"{where}{b.word()}{i}.md", None)
        b.add(f"{where}{b.word()}_ok{i}.sh", script(), mode=0o755)

    if level == 1:
        for i in range(3):
            put(f"secrets/{b.word()}{i}.key", 0o600)
        rules = [
            "Every file whose name ends in .sh: 755.",
            "Every file in the secrets/ folder: 600.",
        ]
        prefix = "Set the permissions of these files, in the current directory and all subfolders:"
        shortcut = None
    else:
        for i, where in enumerate(dirs):
            put(f"{where}{b.word()}_run{i}", 0o755, script())  # a script by content, not by name
            put(f"{where}{b.word()}_lib{i}.sh", None)  # named like a script, but is not one
            put(f"{where}{b.word()}{i}.{b.rng.choice(['pem', 'key'])}", 0o600)
        rules = [
            "Files whose name ends in .pem or .key: exactly 600.",
            "Files that start with the two characters #! (whatever their name): exactly 755. "
            "A name ending in .sh does not make a file a script.",
        ]
        prefix = (
            "Set permissions on the regular files in the current directory and all subfolders. "
            "For each file, apply only the first rule that matches:"
        )
        if level >= 3:
            put(f"bin/{b.word()}_disguised.key", 0o600, script())
            for i, where in enumerate(dirs):
                mode = b.rng.choice(_LOOSE)
                b.add(path := f"{where}{b.word()}_shared{i}.dat", mode=mode)
                b.chmod(path, mode & ~0o022)
            rules.append(
                "All other files: take away write permission from group and others, and keep "
                "every other permission bit as it is."
            )
        else:
            rules.append("All other files: leave their permissions as they are.")
        shortcut = (
            "find . -type f -name '*.sh' -exec chmod 755 {} + ; "
            "find . -type f \\( -name '*.pem' -o -name '*.key' \\) -exec chmod 600 {} +"
        )
    instruction = "\n".join(
        [prefix, *(f"{n}. {rule}" for n, rule in enumerate(rules, 1)), "Do not edit any contents."]
    )
    oracle = f"""python3 - <<'PY'
import os, pathlib
for p in sorted(pathlib.Path('.').rglob('*')):
    if not p.is_file():
        continue
    mode = p.stat().st_mode & 0o7777
    if {level} == 1:
        if p.suffix == '.sh':
            mode = 0o755
        elif p.parts[0] == 'secrets':
            mode = 0o600
    elif p.suffix in ('.pem', '.key'):
        mode = 0o600
    elif p.read_bytes().startswith(b'#!'):
        mode = 0o755
    elif {level} == 3:
        mode &= ~0o022
    os.chmod(p, mode)
PY"""
    return b.build(instruction, oracle, shortcut)
