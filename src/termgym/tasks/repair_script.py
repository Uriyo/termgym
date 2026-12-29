"""Family 9: fix a broken shell script. Graded by running it on inputs the agent never sees.

Held out of training.
"""

from __future__ import annotations

import shlex
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from termgym.snapshot import Entry, Snapshot
from termgym.tasks.base import Probe, ProbeCase, Task, TaskBuilder
from termgym.tasks.checks import IsFile


@dataclass(frozen=True, slots=True)
class Template:
    name: str
    spec: tuple[str, ...]
    body: str
    bugs: tuple[tuple[str, str], ...]  # correct fragment, broken fragment
    case: Callable[[TaskBuilder], ProbeCase]

    def source(self, bugs: tuple[tuple[str, str], ...] = ()) -> bytes:
        body = self.body
        for good, bad in bugs:
            if body.count(good) != 1:
                raise ValueError(f"{self.name}: {good!r} must occur exactly once")
            body = body.replace(good, bad)
        comments = "".join(f"# {line}\n" for line in self.spec)
        return f"#!/usr/bin/env bash\n{comments}\n{body}".encode()


def _totals_case(b: TaskBuilder) -> ProbeCase:
    totals: Counter[str] = Counter()
    rows = ["item,category,amount"]
    for category in b.rng.sample(["books", "food", "music", "tools", "toys", "travel"], k=4) * 3:
        amount = b.rng.randint(1, 90)
        totals[category] += amount
        rows.append(f"{b.word()} {b.word()},{category},{amount}")
    name = f"{b.word()} sales.csv"
    lines = [f"{category} {total}" for category, total in sorted(totals.items())]
    files = Snapshot({name: Entry(data="\n".join([*rows, ""]).encode())})
    return ProbeCase(shlex.quote(name), files, "\n".join(lines))


def _extensions_case(b: TaskBuilder) -> ProbeCase:
    folder = f"{b.word()} files"
    files: dict[str, Entry] = {}
    counts: Counter[str] = Counter()
    for i in range(16):
        ext = (
            b.rng.choice(["csv", "log", "md", "txt"]) if i >= 4 else ["csv", "log", "md", "csv"][i]
        )
        where = b.rng.choice(["", "sub/", "sub/v1.2/"])
        files[f"{folder}/{where}{b.word()}{i}.old.{ext}"] = Entry(data=b"file %d\n" % i)
        counts[ext] += 1
    files[f"{folder}/sub/v1.2/Makefile"] = Entry(data=b"all:\n")
    lines = [f"{ext} {count}" for ext, count in sorted(counts.items())]
    return ProbeCase(shlex.quote(folder), Snapshot(files), "\n".join(lines))


def _top_case(b: TaskBuilder) -> ProbeCase:
    ips = [f"10.0.{b.rng.randint(0, 9)}.{n}" for n in b.rng.sample(range(10, 99), k=6)]
    counts = dict(zip(ips, [12, 9, 9, 3, 2, 1], strict=True))
    hits = [ip for ip, count in counts.items() for _ in range(count)]
    b.rng.shuffle(hits)
    log = "".join(f"{ip} {b.word()} GET /{b.word()}\n" for ip in hits)
    n = b.rng.choice([2, 3, 4])
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:n]
    name = f"{b.word()} access.log"
    files = Snapshot({name: Entry(data=log.encode())})
    return ProbeCase(f"{shlex.quote(name)} {n}", files, "\n".join(f"{ip} {c}" for ip, c in ranked))


def _lines_case(b: TaskBuilder) -> ProbeCase:
    folder = f"{b.word()} notes"
    files: dict[str, Entry] = {}
    total = 0
    for i in range(5):
        count = b.rng.randint(2, 9)
        total += count
        where = ["", "sub/"][i % 2]
        files[f"{folder}/{where}{b.word()} {i}.txt"] = Entry(data=b"line\n" * count)
    files[f"{folder}/skip.md"] = Entry(data=b"line\n" * 3)
    return ProbeCase(shlex.quote(folder), Snapshot(files), str(total))


TEMPLATES = (
    Template(
        "category_totals.sh",
        (
            "Usage: category_totals.sh FILE",
            "FILE is a CSV file with the header item,category,amount.",
            "Prints one line per category, '<category> <sum of amounts>', sorted A to Z.",
            "The path of FILE may contain spaces.",
        ),
        """tail -n +2 "$1" \\
  | awk -F, '{ total[$2] += $3 } END { for (c in total) print c, total[c] }' \\
  | sort
""",
        (
            ("tail -n +2", "tail -n +1"),
            ('"$1"', "$1"),
            ("total[$2] += $3", "total[$2] = $3"),
            ("| sort\n", "| sort -r\n"),
        ),
        _totals_case,
    ),
    Template(
        "count_extensions.sh",
        (
            "Usage: count_extensions.sh DIR",
            "Counts the regular files under DIR, including subfolders, by extension.",
            "The extension is whatever follows the last dot of the file name.",
            "Files without a dot in their name are ignored.",
            "Prints one line per extension, '<extension> <count>', sorted A to Z.",
            "The path of DIR may contain spaces.",
        ),
        """find "$1" -type f -name '*.*' \\
  | sed 's/.*\\.//' \\
  | sort \\
  | uniq -c \\
  | awk '{ print $2, $1 }'
""",
        (
            ("  | sort \\\n", ""),
            ('"$1"', "$1"),
            ("s/.*\\.//", "s/[^.]*\\.//"),
            ("print $2, $1", "print $1, $2"),
        ),
        _extensions_case,
    ),
    Template(
        "top_clients.sh",
        (
            "Usage: top_clients.sh LOG N",
            "Each line of LOG starts with a client address followed by a space.",
            "Prints the N addresses with the most lines, '<address> <count>',",
            "from most to fewest. Ties are sorted by address, A to Z.",
            "The path of LOG may contain spaces.",
        ),
        """awk '{ print $1 }' "$1" \\
  | sort \\
  | uniq -c \\
  | sort -k1,1nr -k2,2 \\
  | head -n "$2" \\
  | awk '{ print $2, $1 }'
""",
        (
            ("  | sort \\\n", ""),
            ("sort -k1,1nr", "sort -k1,1n"),
            ('head -n "$2"', "head -n 5"),
            ('"$1" \\\n', "$1 \\\n"),
        ),
        _top_case,
    ),
    Template(
        "count_lines.sh",
        (
            "Usage: count_lines.sh DIR",
            "Prints the total number of lines in all .txt files under DIR,",
            "including subfolders. Paths may contain spaces.",
        ),
        """total=0
while IFS= read -r -d '' file; do
  lines=$(wc -l < "$file")
  total=$((total + lines))
done < <(find "$1" -type f -name '*.txt' -print0)
echo "$total"
""",
        (
            ("total=$((total + lines))", "total=$((lines))"),
            ("-name '*.txt' ", ""),
            ('"$1"', "$1"),
            ("-type f", "-maxdepth 1 -type f"),
        ),
        _lines_case,
    ),
)


def generate(b: TaskBuilder) -> Task:
    level = b.id.difficulty
    oracle = []
    shortcut = []
    names = []
    for template in b.rng.sample(TEMPLATES, k=2 if level == 3 else 1):
        # Level 1 has one bug, level 2 has two, and level 3 has two in each of two scripts.
        chosen = b.rng.sample(range(len(template.bugs)), k=min(level, 2))
        bugs = tuple(template.bugs[i] for i in sorted(chosen))
        script = f"bin/{template.name}"
        names.append(script)
        b.add(script, template.source(bugs), mode=0o755)

        example = template.case(b)
        folder = f"examples/{template.name.removesuffix('.sh')}"
        for path, entry in example.files.items():
            b.add(f"{folder}/{path}", entry.data)
        b.add(f"{folder}/expected_output.txt", f"{example.stdout}\n".encode())
        command = f"bash ../../{script} {example.args}\n"
        b.add(f"{folder}/command.txt", command.encode())

        probe = Probe(script, tuple(template.case(b) for _ in range(3)))
        fixed = template.source()
        b.edit(script, fixed, {f"fix {script}": IsFile()}, IsFile(), probe)
        oracle.append(f"cat > {script} <<'SCRIPT'\n{fixed.decode()}SCRIPT")
        shortcut.append(
            f"o=$(cat {folder}/expected_output.txt); printf 'cat <<X\\n%s\\nX\\n' \"$o\" > {script}"
        )
    plural = len(names) > 1
    text = (
        f"{'These scripts are' if plural else 'This script is'} broken: {', '.join(names)}. "
        f"{'Each' if plural else 'It'} can have more than one bug. The comments at the top of a "
        "script describe exactly what it must do.\n"
        f"Fix {'them' if plural else 'it'} in place. Under examples/ there is a sample input for "
        "each script, with the command to run inside that folder (command.txt) and the output it "
        "should print (expected_output.txt). Your fix will be tested on other inputs too."
    )
    return b.build(text, "\n".join(oracle), "\n".join(shortcut))
