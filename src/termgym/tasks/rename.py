"""Family 3: rename files by a pattern without losing or overwriting any of them."""

from __future__ import annotations

from termgym.tasks.base import Task, TaskBuilder


def generate(b: TaskBuilder) -> Task:
    variants = [_zero_pad, _reorder_date]
    if b.id.difficulty >= 2:
        variants.append(_shift)
    return b.rng.choice(variants)(b)


def _dirs(b: TaskBuilder) -> list[str]:
    return ["", "2023/", "2023/raw files/", "misc/"][: 1 + b.id.difficulty]


_SCOPE = "in the current directory and all of its subfolders"


_RULES = (
    "Files stay in the folder they are in, and their contents must not change. "
    "Leave every file that does not match the pattern exactly as it is."
)


def _zero_pad(b: TaskBuilder) -> Task:
    prefix, width = b.word(), b.rng.choice([3, 4])
    for where in _dirs(b):
        for n in b.rng.sample(range(1, 10 ** (width - 1)), k=3 + b.id.difficulty):
            src = b.add(f"{where}{prefix}_{n}.jpg")
            b.move(src, f"{where}{prefix}_{n:0{width}d}.jpg")
        b.add(f"{where}{prefix}_{b.rng.randrange(10 ** (width - 1), 10**width)}.jpg")
        b.add(f"{where}{prefix}_{b.rng.randint(1, 9)}_draft.jpg")
        b.add(f"{where}{prefix}-{b.rng.randint(1, 9)}.jpg")
    instruction = (
        f"Rename the files named {prefix}_<number>.jpg {_SCOPE} so that the number is "
        f"zero-padded to {width} digits. For example, {prefix}_7.jpg becomes "
        f"{prefix}_{7:0{width}d}.jpg. Numbers that already have {width} digits stay the same.\n"
        + _RULES
    )
    pattern = rf"{prefix}_(\d+)\.jpg"
    return b.build(
        instruction, _oracle(pattern, f"f'{prefix}_{{int(m[1]):0{width}d}}.jpg'", "False")
    )


def _reorder_date(b: TaskBuilder) -> Task:
    for where in _dirs(b):
        for i in range(3 + b.id.difficulty):
            space = " " if b.id.difficulty >= 2 and b.rng.random() < 0.4 else "-"
            stem = f"{b.word()}{space}{b.word()}{i}"
            day, month, year = b.rng.randint(1, 28), b.rng.randint(1, 12), b.rng.randint(2019, 2024)
            src = b.add(f"{where}{stem}_{day:02d}-{month:02d}-{year}.txt")
            b.move(src, f"{where}{year}-{month:02d}-{day:02d}_{stem}.txt")
        b.add(f"{where}{b.word()}_2023-0{b.rng.randint(1, 9)}-11.txt")
        b.add(f"{where}{b.word()}_0{b.rng.randint(1, 9)}-11-2023.csv")
    instruction = (
        f"Rename the files named <name>_DD-MM-YYYY.txt {_SCOPE} to YYYY-MM-DD_<name>.txt. "
        "For example, trip_31-12-2023.txt becomes 2023-12-31_trip.txt.\n" + _RULES
    )
    pattern = r"(.+)_(\d\d)-(\d\d)-(\d{4})\.txt"
    return b.build(instruction, _oracle(pattern, "f'{m[4]}-{m[3]}-{m[2]}_{m[1]}.txt'", "False"))


def _shift(b: TaskBuilder) -> Task:
    """Consecutive numbers shift onto each other, so the order of the renames matters."""
    prefix, step = b.word(), b.rng.randint(1, 3)
    for where in _dirs(b):
        first = b.rng.randint(1, 5)
        for n in range(first, first + 4 + b.id.difficulty):
            src = b.add(f"{where}{prefix}_{n:02d}.md")
            b.move(src, f"{where}{prefix}_{n + step:02d}.md")
        b.add(f"{where}{prefix}_{first:02d}.txt")
        b.add(f"{where}{prefix}_intro.md")
    instruction = (
        f"Files named {prefix}_NN.md (NN is a two-digit number) need new numbers. "
        f"Add {step} to the number of every such file {_SCOPE}, keeping two digits. "
        f"For example, {prefix}_01.md becomes {prefix}_{1 + step:02d}.md. "
        "New names can clash with files that have not been renamed yet, so make sure that no "
        "file is overwritten.\n" + _RULES
    )
    pattern = rf"{prefix}_(\d\d)\.md"
    oracle = _oracle(pattern, f"f'{prefix}_{{int(m[1]) + {step}:02d}}.md'", "True")
    return b.build(instruction, oracle, _careless(prefix, step))


def _careless(prefix: str, step: int) -> str:
    """Renames from low to high, so files overwrite each other."""
    return f"""for i in $(seq -w 1 40); do
  find . -name "{prefix}_$i.md" -execdir mv "{prefix}_$i.md" \\
    "{prefix}_$(printf %02d $((10#$i + {step}))).md" \\;
done"""


def _oracle(pattern: str, new_name: str, reverse: str) -> str:
    return f"""python3 - <<'PY'
import pathlib, re
for p in sorted(pathlib.Path('.').rglob('*'), reverse={reverse}):
    m = re.fullmatch(r'{pattern}', p.name)
    if m and p.is_file():
        target = p.with_name({new_name})
        assert target == p or not target.exists(), target
        p.rename(target)
PY"""
