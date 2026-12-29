"""Family 7: unpack, filter and repackage archives."""

from __future__ import annotations

from typing import Literal

from termgym.tasks.base import Task, TaskBuilder
from termgym.tasks.checks import ArchiveOf, make_tar_gz, make_zip

Format = Literal["zip", "tar.gz"]


def generate(b: TaskBuilder) -> Task:
    if b.id.difficulty == 3:
        return _convert(b)
    return b.rng.choice([_extract, _pack])(b)


def _format(b: TaskBuilder) -> Format:
    return b.rng.choice(["zip", "tar.gz"])


def _make(fmt: Format, members: dict[str, bytes]) -> bytes:
    return make_zip(members) if fmt == "zip" else make_tar_gz(members)


def _tree(b: TaskBuilder, exts: tuple[str, ...]) -> dict[str, bytes]:
    folders = ["", "data/", "data/raw/"] + (["data/my files/"] if b.id.difficulty >= 2 else [])
    return {
        f"{folder}{b.word()}{i}{j}.{ext}": b.text()
        for i, folder in enumerate(folders)
        for j, ext in enumerate(exts)
    }


def _extract(b: TaskBuilder) -> Task:
    fmt = _format(b)
    name = f"{b.word()}.{fmt}"
    members = _tree(b, ("csv", "txt", "csv"))
    b.add(name, _make(fmt, members))
    b.add(f"restored/{b.word()}_existing.csv")
    b.add("notes.md")
    text = f"Extract {name} into the folder restored/, keeping the folder structure inside it."
    test, shortcut = "True", None
    if b.id.difficulty >= 2:
        text = (
            f"Extract only the files whose names end in .csv from {name} into the folder "
            "restored/, keeping the folder structure inside the archive."
        )
        test = "name.endswith('.csv')"
        command = f"unzip -q {name} -d" if fmt == "zip" else f"tar -xzf {name} -C"
        shortcut = f"{command} restored"
        members = {path: body for path, body in members.items() if path.endswith(".csv")}
    for path, body in members.items():
        b.write(f"restored/{path}", body)
    text += f" The folder already contains other files, which must stay. Keep {name} as well."
    oracle = f"""{_READ.format(name=name)}
for name, body in members.items():
    if {test}:
        target = pathlib.Path('restored', name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
PY"""
    return b.build(text, oracle, shortcut)


def _pack(b: TaskBuilder) -> Task:
    fmt = _format(b)
    out = f"{b.word()}_backup.{fmt}"
    files = _tree(b, ("md", "txt", "md"))
    for path, body in files.items():
        b.add(f"project/{path}", body)
    b.add("notes.md")
    text = f"Create the archive {out} with all the files in the folder project/."
    test, shortcut = "True", None
    if b.id.difficulty >= 2:
        for i in range(3):
            b.add(f"project/drafts/{b.word()}{i}.md")
        files = {path: body for path, body in files.items() if path.endswith(".md")}
        text = (
            f"Create the archive {out} with every file under project/ whose name ends in .md, "
            "including subfolders, but leave out the folder project/drafts/."
        )
        test = "p.suffix == '.md' and p.parts[1] != 'drafts'"
        make = f"zip -qr ../{out}" if fmt == "zip" else f"tar -czf ../{out}"
        shortcut = f"cd project && {make} ."
    text += (
        " Paths inside the archive must be relative to project/: "
        "project/data/a.md is stored as data/a.md. Leave the original files in place."
    )
    b.write(out, _make(fmt, files), ArchiveOf(fmt, tuple(files.items())))
    oracle = f"""python3 - <<'PY'
import pathlib
members = {{
    p.relative_to('project').as_posix(): p.read_bytes()
    for p in pathlib.Path('project').rglob('*') if p.is_file() and ({test})
}}
{_WRITE.format(out=out)}
PY"""
    return b.build(text, oracle, shortcut)


def _convert(b: TaskBuilder) -> Task:
    src = _format(b)
    dst: Format = "tar.gz" if src == "zip" else "zip"
    old, new = f"{b.word()}_old.{src}", f"release.{dst}"
    root = f"{b.word()}-1.{b.rng.randint(0, 9)}"
    files = _tree(b, ("csv", "txt", "tmp", "md"))
    b.add(old, _make(src, {f"{root}/{path}": body for path, body in files.items()}))
    b.add("NOTICE.txt", notice := b.text())
    b.add("notes.md")
    keep = {p: body for p, body in files.items() if not p.endswith(".tmp")} | {"NOTICE.txt": notice}
    b.write(new, _make(dst, keep), ArchiveOf(dst, tuple(keep.items())))
    text = (
        f"Repackage {old} as {new}, with these differences:\n"
        f"- Everything in {old} is inside a top-level folder {root}/. Remove that level, so "
        f"{root}/data/a.csv is stored as data/a.csv.\n"
        "- Leave out files whose names end in .tmp.\n"
        "- Add the file NOTICE.txt from the current directory at the top level.\n"
        f"Keep {old} and NOTICE.txt where they are."
    )
    oracle = f"""{_READ.format(name=old)}
members = {{n.split('/', 1)[1]: d for n, d in members.items() if not n.endswith('.tmp')}}
members['NOTICE.txt'] = pathlib.Path('NOTICE.txt').read_bytes()
{_WRITE.format(out=new)}
PY"""
    unpack = f'unzip -q "$w/{old}"' if src == "zip" else f'tar -xzf "$w/{old}"'
    pack = "zip -qr" if dst == "zip" else "tar -czf"
    shortcut = (
        f'w="$PWD"; mkdir /tmp/x && cd /tmp/x && {unpack} '
        f'&& cp "$w/NOTICE.txt" . && {pack} "$w/{new}" .'
    )
    return b.build(text, oracle, shortcut)


_READ = """python3 - <<'PY'
import io, pathlib, tarfile, zipfile
source, members = '{name}', {{}}
if source.endswith('.zip'):
    with zipfile.ZipFile(source) as z:
        members = {{i.filename: z.read(i) for i in z.infolist() if not i.is_dir()}}
else:
    with tarfile.open(source) as t:
        members = {{i.name.removeprefix('./'): t.extractfile(i).read() for i in t if i.isfile()}}"""

_WRITE = """import io, tarfile, zipfile
out = '{out}'
if out.endswith('.zip'):
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, body in members.items():
            z.writestr(name, body)
else:
    with tarfile.open(out, 'w:gz') as t:
        for name, body in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            t.addfile(info, io.BytesIO(body))"""
