"""Family 10: a small data-delivery job whose later steps depend on the earlier ones."""

from __future__ import annotations

from termgym.snapshot import Entry
from termgym.tasks.base import Task, TaskBuilder
from termgym.tasks.checks import (
    ArchiveOf,
    ConfigKey,
    JsonValue,
    OtherConfigKeys,
    canonical,
    load_config,
    make_tar_gz,
    make_zip,
)

_OPTIONAL = ("clean", "rename", "summary", "pack", "config")


def _table(b: TaskBuilder) -> tuple[bytes, int]:
    amounts = [b.rng.randint(1, 500) for _ in range(b.rng.randint(3, 8))]
    rows = [f"{b.word()}{i},{amount}" for i, amount in enumerate(amounts)]
    return "\n".join(["item,amount", *rows, ""]).encode(), sum(amounts)


def generate(b: TaskBuilder) -> Task:
    level = b.id.difficulty
    chosen = b.rng.sample(_OPTIONAL, k=(1, 3, 5)[level - 1])
    steps = [step for step in _OPTIONAL if step in chosen]
    members: dict[str, bytes] = {}
    data: dict[str, tuple[bytes, int]] = {}  # final name in data/ -> content, total

    for i in range(2 + 2 * level):
        day, month, year = b.rng.randint(1, 28), b.rng.randint(1, 12), b.rng.randint(2020, 2024)
        table = _table(b)
        members[f"{b.word()}{i}_{day:02d}-{month:02d}-{year}.csv"] = table[0]
        old = [*members][-1]
        stem = old.rpartition("_")[0]
        data[f"{year}-{month:02d}-{day:02d}_{stem}.csv" if "rename" in steps else old] = table
    members["manifest.txt"] = b.text()
    members["partial.csv.tmp"] = b.text()
    arrived = len(data)
    for name, (body, _) in data.items():
        b.write(f"data/{name}", body)

    archive = f"inbox/batch.{b.rng.choice(['zip', 'tar.gz'])}"
    b.add(archive, (make_zip if archive.endswith("zip") else make_tar_gz)(members))
    b.add("data/README.txt")
    b.add("notes.md")
    if level >= 2:
        table = _table(b)
        b.add("data/previous.csv", table[0])
        data["previous.csv"] = table

    text = [
        f"Extract only the files whose names end in .csv from {archive} into data/. "
        "Keep the archive."
    ]
    if "clean" in steps:
        for i in range(1 + level):
            b.delete(b.add(f"data/{b.word()}{i}.csv.old"))
        text.append("Delete the files in data/ whose names end in .old.")
    if "rename" in steps:
        text.append(
            "Rename the CSV files you extracted from <name>_DD-MM-YYYY.csv to "
            "YYYY-MM-DD_<name>.csv. For example, trip_31-12-2023.csv becomes 2023-12-31_trip.csv."
        )
    if "summary" in steps:
        summary = {name: total for name, (_, total) in data.items()}
        b.write("summary.json", canonical(summary).encode(), JsonValue.of(summary))
        text.append(
            "Write summary.json: one object that maps the name of every .csv file now in data/ "
            "(without the folder) to the sum of its amount column, as a number."
        )
    if "pack" in steps:
        packed = {name: body for name, (body, _) in data.items()}
        check = ArchiveOf("tar.gz", tuple(packed.items()))
        b.write("outbox/data.tar.gz", make_tar_gz(packed), check)
        text.append(
            "Create outbox/data.tar.gz with every .csv file now in data/. "
            "Store them at the top level of the archive, without the data/ folder."
        )
    if "config" in steps:
        old_ini = b"[batch]\nstatus = waiting\nfiles = 0\n\n[mail]\nstatus = waiting\nfiles = 0\n"
        new_ini = old_ini.replace(b"waiting\nfiles = 0", f"done\nfiles = {arrived}".encode(), 1)
        b.add("job.ini", old_ini)
        keys = (("batch", "status"), ("batch", "files"))
        before, after = (load_config("ini", Entry(data=d)) for d in (old_ini, new_ini))
        rest = tuple(sorted((k, v) for k, v in before.items() if k not in keys))
        b.edit(
            "job.ini",
            new_ini,
            {f"job.ini: {k[1]}": ConfigKey("ini", k, after[k]) for k in keys},
            OtherConfigKeys("ini", keys, rest),
        )
        text.append(
            "In the [batch] section of job.ini, set status to done and files to the number of "
            "CSV files you extracted from the archive."
        )
    listing = "\n".join(f"{n}. {step}" for n, step in enumerate(text, 1))
    return b.build(f"Do these steps in order:\n{listing}", _oracle(archive, steps))


def _oracle(archive: str, steps: list[str]) -> str:
    return f"""python3 - <<'PY'
import configparser, csv, json, pathlib, re, shutil, tarfile
steps, data = {steps!r}, pathlib.Path('data')
unpacked = pathlib.Path('/tmp/unpacked')
shutil.unpack_archive('{archive}', unpacked)
new = [pathlib.Path(shutil.copy(p, data)) for p in unpacked.iterdir() if p.suffix == '.csv']
if 'clean' in steps:
    for p in data.glob('*.old'):
        p.unlink()
if 'rename' in steps:
    for p in new:
        m = re.fullmatch(r'(.+)_(\\d\\d)-(\\d\\d)-(\\d{{4}})\\.csv', p.name)
        p.rename(data / f'{{m[4]}}-{{m[3]}}-{{m[2]}}_{{m[1]}}.csv')
tables = sorted(data.glob('*.csv'))
if 'summary' in steps:
    totals = {{p.name: sum(int(r['amount']) for r in csv.DictReader(p.open())) for p in tables}}
    pathlib.Path('summary.json').write_text(json.dumps(totals, indent=1))
if 'pack' in steps:
    pathlib.Path('outbox').mkdir()
    with tarfile.open('outbox/data.tar.gz', 'w:gz') as t:
        for p in tables:
            t.add(p, p.name)
if 'config' in steps:
    ini = configparser.ConfigParser()
    ini.read('job.ini')
    ini['batch'].update(status='done', files=str(len(new)))
    with open('job.ini', 'w') as f:
        ini.write(f)
PY"""
