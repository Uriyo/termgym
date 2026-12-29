"""In-memory filesystem trees.

A Snapshot is used for all three states that matter to a task: the starting files, the
expected result, and what the agent actually left behind. Archives that come back from a
sandbox are untrusted, so they are parsed in memory and never extracted to the host disk.
"""

from __future__ import annotations

import hashlib
import io
import posixpath
import tarfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Literal

Kind = Literal["file", "symlink", "other"]

AGENT_UID = 1000
DEFAULT_MTIME = 1_704_067_200  # 2024-01-01 00:00:00 UTC


@dataclass(frozen=True, slots=True)
class Entry:
    """One non-directory path. `data` is file content, or the target of a symlink."""

    kind: Kind = "file"
    data: bytes = b""
    mode: int = 0o644
    mtime: int = DEFAULT_MTIME

    def same_content(self, other: Entry | None) -> bool:
        return other is not None and self.kind == other.kind and self.data == other.data


class Snapshot(Mapping[str, Entry]):
    """Immutable mapping from relative POSIX path to Entry.

    Directories are implied by the paths inside them, so empty directories are not
    represented and never affect grading.
    """

    def __init__(self, entries: Mapping[str, Entry]) -> None:
        self._entries = dict(sorted(entries.items()))

    def __getitem__(self, path: str) -> Entry:
        return self._entries[path]

    def __iter__(self) -> Iterator[str]:
        return iter(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def __repr__(self) -> str:
        return f"Snapshot({len(self)} paths, {self.digest()})"

    def digest(self) -> str:
        return hashlib.sha256(self.to_tar()).hexdigest()

    def to_tar(self) -> bytes:
        """Serialise deterministically: equal snapshots give identical bytes."""
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
            for directory in self._directories():
                info = self._header(directory, 0o755, DEFAULT_MTIME)
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            for path, entry in self._entries.items():
                info = self._header(path, entry.mode, entry.mtime)
                if entry.kind == "symlink":
                    info.type = tarfile.SYMTYPE
                    info.linkname = entry.data.decode()
                    tar.addfile(info)
                elif entry.kind == "file":
                    info.size = len(entry.data)
                    tar.addfile(info, io.BytesIO(entry.data))
                else:
                    raise ValueError(f"cannot serialise special file {path!r}")
        return buf.getvalue()

    def _directories(self) -> list[str]:
        found: set[str] = set()
        for path in self._entries:
            parent = posixpath.dirname(path)
            while parent:
                found.add(parent)
                parent = posixpath.dirname(parent)
        return sorted(found)

    @staticmethod
    def _header(path: str, mode: int, mtime: int) -> tarfile.TarInfo:
        # The "./" prefix keeps names such as "-rf.txt" from ever looking like an option.
        info = tarfile.TarInfo(f"./{path}")
        info.mode, info.mtime, info.uid, info.gid = mode, mtime, AGENT_UID, AGENT_UID
        return info

    @classmethod
    def from_tar(cls, raw: bytes) -> Snapshot:
        entries: dict[str, Entry] = {}
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
            for info in tar:
                path = posixpath.normpath(info.name).lstrip("/")
                if info.isdir() or path == ".":
                    continue
                kind: Kind = "other"
                data = b""
                if info.isfile() or info.islnk():
                    source = tar.extractfile(info)  # follows hard links inside the archive
                    if source is not None:
                        kind, data = "file", source.read()
                elif info.issym():
                    kind, data = "symlink", info.linkname.encode("utf-8", "surrogateescape")
                entries[path] = Entry(kind, data, info.mode & 0o7777, int(info.mtime))
        return cls(entries)
