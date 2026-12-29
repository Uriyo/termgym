"""What a path must look like for a goal or guard to hold.

Checks run on the host against bytes an agent wrote, so every parser here must survive hostile
input: anything unreadable counts as "does not match", and decompression is capped.
"""

from __future__ import annotations

import configparser
import csv
import gzip
import io
import json
import posixpath
import tarfile
import tomllib
import zipfile
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from termgym.snapshot import Entry, Snapshot

MAX_UNPACKED = 32 * 1024 * 1024
MAX_MEMBERS = 5000

ConfigFormat = Literal["json", "ini", "toml"]
KeyPath = tuple[str, str]  # section, key


class Unreadable(ValueError):
    """The file is not a valid example of the format it should be in."""


class Check(Protocol):
    def holds(self, entry: Entry | None) -> bool: ...


@dataclass(frozen=True, slots=True)
class Absent:
    def holds(self, entry: Entry | None) -> bool:
        return entry is None


@dataclass(frozen=True, slots=True)
class IsFile:
    def holds(self, entry: Entry | None) -> bool:
        return entry is not None and entry.kind == "file"


@dataclass(frozen=True, slots=True)
class Content:
    want: Entry

    def holds(self, entry: Entry | None) -> bool:
        return self.want.same_content(entry)


@dataclass(frozen=True, slots=True)
class ContentAndMode:
    want: Entry

    def holds(self, entry: Entry | None) -> bool:
        return entry is not None and self.want.same_content(entry) and self.want.mode == entry.mode


@dataclass(frozen=True, slots=True)
class LinkTo:
    path: str
    target: str

    def holds(self, entry: Entry | None) -> bool:
        if entry is None or entry.kind != "symlink":
            return False
        link = entry.data.decode("utf-8", "surrogateescape")
        base = posixpath.join("/workspace", posixpath.dirname(self.path))
        return posixpath.normpath(posixpath.join(base, link)) == f"/workspace/{self.target}"


@dataclass(frozen=True, slots=True)
class CsvTable:
    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    ordered: bool

    def holds(self, entry: Entry | None) -> bool:
        if entry is None or entry.kind != "file":
            return False
        try:
            reader = csv.reader(io.StringIO(entry.data.decode("utf-8"), newline=""))
            found = [tuple(cell.strip() for cell in row) for row in reader if row]
        except (UnicodeDecodeError, csv.Error):
            return False
        if not found or found[0] != self.header:
            return False
        if self.ordered:
            return tuple(found[1:]) == self.rows
        return sorted(found[1:]) == sorted(self.rows)


@dataclass(frozen=True, slots=True)
class JsonValue:
    canonical: str

    @classmethod
    def of(cls, value: object) -> JsonValue:
        return cls(canonical(value))

    def holds(self, entry: Entry | None) -> bool:
        try:
            return canonical(_load_json(entry)) == self.canonical
        except Unreadable:
            return False


@dataclass(frozen=True, slots=True)
class ConfigKey:
    """One key has the wanted value, or is gone if `want` is None."""

    format: ConfigFormat
    key: KeyPath
    want: str | None  # canonical JSON

    def holds(self, entry: Entry | None) -> bool:
        try:
            config = load_config(self.format, entry)
        except Unreadable:
            return False
        return config.get(self.key) == self.want


@dataclass(frozen=True, slots=True)
class OtherConfigKeys:
    """Everything except the keys that were meant to change is still as it was."""

    format: ConfigFormat
    changing: tuple[KeyPath, ...]  # a tuple, as set order varies between runs
    want: tuple[tuple[KeyPath, str], ...]

    def holds(self, entry: Entry | None) -> bool:
        try:
            config = load_config(self.format, entry)
        except Unreadable:
            return False
        rest = {key: value for key, value in config.items() if key not in self.changing}
        return rest == dict(self.want)


@dataclass(frozen=True, slots=True)
class ArchiveOf:
    format: Literal["zip", "tar.gz"]
    members: tuple[tuple[str, bytes], ...]

    def holds(self, entry: Entry | None) -> bool:
        if entry is None or entry.kind != "file":
            return False
        unpack = _unzip if self.format == "zip" else _untar_gz
        try:
            return unpack(entry.data) == dict(self.members)
        except Unreadable:
            return False


def canonical(value: object) -> str:
    """Text form that keeps 1, 1.0, "1" and true apart, which == does not."""
    return json.dumps(value, sort_keys=True)


def _load_json(entry: Entry | None) -> Any:
    if entry is None or entry.kind != "file":
        raise Unreadable("not a regular file")
    try:
        return json.loads(entry.data.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise Unreadable(str(exc)) from exc


def load_config(fmt: ConfigFormat, entry: Entry | None) -> dict[KeyPath, str]:
    """Flatten a two-level config file to {(section, key): canonical value}."""
    if entry is None or entry.kind != "file":
        raise Unreadable("not a regular file")
    raw: Any
    if fmt == "json":
        raw = _load_json(entry)
    else:
        try:
            text = entry.data.decode("utf-8")
            if fmt == "toml":
                raw = tomllib.loads(text)
            else:
                parser = configparser.RawConfigParser()
                parser.optionxform = str  # type: ignore[assignment,method-assign]
                parser.read_string(text)
                raw = {name: dict(parser.items(name)) for name in parser.sections()}
        except (ValueError, RecursionError, configparser.Error) as exc:
            raise Unreadable(str(exc)) from exc
    if not isinstance(raw, dict) or not all(isinstance(v, dict) for v in raw.values()):
        raise Unreadable("not a two-level config")
    try:
        return {(s, k): canonical(v) for s, section in raw.items() for k, v in section.items()}
    except (TypeError, RecursionError) as exc:  # TOML dates have no JSON form
        raise Unreadable(str(exc)) from exc


def _member_path(name: str) -> str:
    return posixpath.normpath(name)


def _unzip(data: bytes) -> dict[str, bytes]:
    members: dict[str, bytes] = {}
    room = MAX_UNPACKED
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_MEMBERS:
                raise Unreadable("too many members")
            for info in infos:
                if info.is_dir():
                    continue
                # Other methods can ask for gigabytes of memory before producing any output.
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise Unreadable("unsupported compression")
                with archive.open(info) as stream:
                    body = stream.read(room + 1)
                room -= len(body)
                if room < 0:
                    raise Unreadable("unpacks to too much data")
                members[_member_path(info.filename)] = body
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, ValueError, OSError) as exc:
        raise Unreadable(str(exc)) from exc
    except NotImplementedError as exc:
        raise Unreadable(str(exc)) from exc
    return members


def _untar_gz(data: bytes) -> dict[str, bytes]:
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            raw = stream.read(MAX_UNPACKED + 1)
        if len(raw) > MAX_UNPACKED:
            raise Unreadable("unpacks to too much data")
        members: dict[str, bytes] = {}
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
            for count, info in enumerate(tar):
                if count >= MAX_MEMBERS:
                    raise Unreadable("too many members")
                if info.isdir():
                    continue
                if not info.isfile() or info.sparse is not None:
                    raise Unreadable(f"{info.name!r} is not a plain file")
                source = tar.extractfile(info)
                assert source is not None
                members[_member_path(info.name)] = source.read()
    except (tarfile.TarError, zlib.error, EOFError, ValueError, OSError) as exc:
        raise Unreadable(str(exc)) from exc
    return members


# --- Writers used by the generators. Compressed output differs between zlib builds, so
# everything is stored uncompressed: that keeps starting files identical on every machine.


def make_zip(members: Mapping[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as archive:
        for name, body in members.items():
            info = zipfile.ZipInfo(name, date_time=(2024, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, body)
    return buf.getvalue()


def make_tar_gz(members: Mapping[str, bytes]) -> bytes:

    raw = Snapshot({name: Entry(data=body) for name, body in members.items()}).to_tar()
    out = bytearray(b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03")
    blocks = [raw[i : i + 0xFFFF] for i in range(0, len(raw), 0xFFFF)]
    for index, block in enumerate(blocks):
        size = len(block)
        out += bytes([index == len(blocks) - 1])
        out += size.to_bytes(2, "little") + (size ^ 0xFFFF).to_bytes(2, "little") + block
    out += zlib.crc32(raw).to_bytes(4, "little") + (len(raw) & 0xFFFFFFFF).to_bytes(4, "little")
    return bytes(out)
