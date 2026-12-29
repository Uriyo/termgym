"""Semantic checks accept equivalent files and survive hostile ones."""

import gzip
import io
import tarfile
import zipfile

import pytest

from termgym.snapshot import Entry
from termgym.tasks import checks
from termgym.tasks.checks import (
    ArchiveOf,
    ConfigFormat,
    ConfigKey,
    CsvTable,
    JsonValue,
    LinkTo,
    OtherConfigKeys,
    make_tar_gz,
    make_zip,
)


def file(data: bytes) -> Entry:
    return Entry(data=data)


def test_json_ignores_layout_but_not_types() -> None:
    check = JsonValue.of({"a": 1, "b": "x"})
    assert check.holds(file(b'{\n  "b": "x",\n  "a": 1}\n'))
    for wrong in (b'{"a": "1", "b": "x"}', b'{"a": true, "b": "x"}', b'{"a": 1.0, "b": "x"}'):
        assert not check.holds(file(wrong))


def test_csv_order_only_matters_when_asked() -> None:
    rows = (("x", "2"), ("y", "1"))
    swapped = file(b"k,n\r\ny,1\r\nx, 2\r\n")
    assert CsvTable(("k", "n"), rows, ordered=False).holds(swapped)
    assert not CsvTable(("k", "n"), rows, ordered=True).holds(swapped)
    assert not CsvTable(("k", "n"), rows, ordered=False).holds(file(b"k,n\nx,2\ny,1\ny,1\n"))


@pytest.mark.parametrize(
    ("fmt", "good", "collateral"),
    [
        ("json", b'{"a":{"p":2},"b":{"p":1}}', b'{"a":{"p":2},"b":{"p":2}}'),
        ("toml", b"[b]\np=1\n[a]\np = 2 # hi", b"[a]\np=2\n[b]\np=2"),
        ("ini", b"[a]\np=1\n[b]\np: 1".replace(b"p=1", b"p=2"), b"[a]\np=2\n[b]\np=2"),
    ],
)
def test_config_goal_and_guard(fmt: ConfigFormat, good: bytes, collateral: bytes) -> None:
    one, two = ('"1"', '"2"') if fmt == "ini" else ("1", "2")
    goal = ConfigKey(fmt, ("a", "p"), two)
    guard = OtherConfigKeys(fmt, (("a", "p"),), ((("b", "p"), one),))
    assert goal.holds(file(good)) and guard.holds(file(good))
    assert goal.holds(file(collateral)) and not guard.holds(file(collateral))


def test_removed_key_needs_a_readable_file() -> None:
    gone = ConfigKey("json", ("a", "p"), None)
    assert gone.holds(file(b'{"a": {}}'))
    assert not gone.holds(file(b"")) and not gone.holds(None)


@pytest.mark.parametrize("link", ["../keep.txt", "/workspace/keep.txt", "./../sub/../keep.txt"])
def test_links_may_be_relative_or_absolute(link: str) -> None:
    assert LinkTo("sub/a", "keep.txt").holds(Entry("symlink", link.encode()))
    assert not LinkTo("sub/a", "other.txt").holds(Entry("symlink", link.encode()))
    assert not LinkTo("sub/a", "keep.txt").holds(file(b"copy"))


def tar_gz(*members: tuple[tarfile.TarInfo, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for info, body in members:
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return buf.getvalue()


def test_archives_match_on_members_not_bytes() -> None:
    want = (("a.txt", b"1"), ("d/b.txt", b"2"))
    entries = [(tarfile.TarInfo(f"./{name}"), body) for name, body in reversed(want)]
    assert ArchiveOf("tar.gz", want).holds(file(tar_gz(*entries)))
    assert ArchiveOf("tar.gz", want).holds(file(make_tar_gz(dict(want))))
    assert ArchiveOf("zip", want).holds(file(make_zip(dict(want))))
    assert not ArchiveOf("zip", want).holds(file(make_tar_gz(dict(want))))
    assert not ArchiveOf("tar.gz", want).holds(file(tar_gz(*entries[:1])))


def test_hostile_files_are_rejected_not_fatal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checks, "MAX_UNPACKED", 1_000_000)
    zeros = bytes(5_000_000)
    link = tarfile.TarInfo("a")
    link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"

    def zipped(method: int) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", method) as archive:
            archive.writestr("a", zeros)
        return buf.getvalue()

    deep = b"[" * 200_000
    nasty = [
        b"",
        b"\xff\xfe\x00",
        deep,
        b'{"a":' * 200_000,
        b"a = " + deep,
        b"1" * 10_000,
        b"d = 2024-01-01\n",
        b'"' + b"x" * 200_000,
        gzip.compress(zeros),
        make_tar_gz({"a": b"1"})[:-20],
        tar_gz((link, b"")),
        zipped(zipfile.ZIP_DEFLATED),
        zipped(zipfile.ZIP_LZMA),
    ]
    formats: tuple[ConfigFormat, ...] = ("json", "ini", "toml")
    every = [
        JsonValue.of({}),
        CsvTable(("a",), (), ordered=True),
        ArchiveOf("zip", (("a", b"1"),)),
        ArchiveOf("tar.gz", (("a", b"1"),)),
        *(ConfigKey(fmt, ("a", "b"), "1") for fmt in formats),
        *(OtherConfigKeys(fmt, (), ((("a", "b"), "1"),)) for fmt in formats),
    ]
    for check in every:
        for data in nasty:
            assert not check.holds(file(data)), (check, data[:20])
        assert not check.holds(None)
        assert not check.holds(Entry("symlink", b"/etc/passwd"))
