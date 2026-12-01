"""Safe, streaming access to export archives.

Archive member names are never used as filesystem paths: each leaf file is streamed to a temp
file with a generated name, so zip-slip is impossible by construction. Unsafe names, symlinks,
too many entries, too much uncompressed data, or too-deep nesting abort the whole archive.

Layout: outer .zip → <root>/<Category>/[<Subcategory>/]<Metric>.zip → <Metric>.csv
Nested members are detected by magic bytes (zip or gzip), up to MAX_DEPTH levels.
"""

import gzip
import stat
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO

ZIP_MAGIC = b"PK\x03\x04"
ZIP_EMPTY_MAGIC = b"PK\x05\x06"
GZIP_MAGIC = b"\x1f\x8b"
MAX_DEPTH = 2  # nesting levels below the outer archive
CHUNK = 1024 * 1024
STRIP_SUFFIXES = (".zip", ".gz", ".csv", ".tgz")


class ArchiveError(Exception):
    """The archive is unsafe or unreadable; nothing from it should be loaded."""


@dataclass(frozen=True)
class Limits:
    max_total_bytes: int
    max_entries: int


@dataclass(frozen=True)
class Member:
    """One leaf file. `parts` is the logical path below the export root, without extensions,
    e.g. ("Cache", "CLPR", "Usage_Rate"). `path` is a temp file valid until the next item."""

    parts: tuple[str, ...]
    path: Path
    source: str  # original member name, for messages


class _Budget:
    def __init__(self, limits: Limits) -> None:
        self.limits = limits
        self.bytes = 0
        self.entries = 0

    def add_entries(self, n: int) -> None:
        self.entries += n
        if self.entries > self.limits.max_entries:
            raise ArchiveError(f"too many entries (> {self.limits.max_entries})")

    def add_bytes(self, n: int) -> None:
        self.bytes += n
        if self.bytes > self.limits.max_total_bytes:
            mb = self.limits.max_total_bytes // (1024 * 1024)
            raise ArchiveError(f"uncompressed size exceeds limit ({mb} MB)")


def safe_parts(name: str) -> tuple[str, ...]:
    """Validate a member name and split it into parts. Raises ArchiveError if unsafe."""
    norm = name.replace("\\", "/")
    if norm.startswith("/") or (len(norm) > 1 and norm[1] == ":"):
        raise ArchiveError(f"absolute path in archive: {name!r}")
    parts = tuple(p for p in PurePosixPath(norm).parts if p not in ("", "."))
    if any(p == ".." for p in parts):
        raise ArchiveError(f"path traversal in archive: {name!r}")
    if any("\x00" in p for p in parts):
        raise ArchiveError(f"invalid character in archive path: {name!r}")
    return parts


def strip_suffixes(name: str) -> str:
    lowered = name.lower()
    changed = True
    while changed:
        changed = False
        for suf in STRIP_SUFFIXES:
            if lowered.endswith(suf) and len(lowered) > len(suf):
                name, lowered = name[: -len(suf)], lowered[: -len(suf)]
                changed = True
    return name


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode)


def _copy_limited(src: IO[bytes], dst: IO[bytes], budget: _Budget) -> None:
    while chunk := src.read(CHUNK):
        budget.add_bytes(len(chunk))
        dst.write(chunk)


def _check_zip(zf: zipfile.ZipFile, budget: _Budget) -> list[zipfile.ZipInfo]:
    infos = zf.infolist()
    budget.add_entries(len(infos))
    declared = 0
    for info in infos:
        safe_parts(info.filename)
        if _is_symlink(info):
            raise ArchiveError(f"symlink in archive: {info.filename!r}")
        declared += info.file_size
    if budget.bytes + declared > budget.limits.max_total_bytes:
        raise ArchiveError("declared uncompressed size exceeds limit")
    return [i for i in infos if not i.is_dir()]


class ExportArchive:
    """Iterate leaf files of an export archive safely."""

    def __init__(
        self,
        archive: Path,
        work_dir: Path,
        limits: Limits,
        include: Callable[[tuple[str, ...]], bool] | None = None,
    ) -> None:
        """`include` filters outer members by logical path (suffixes stripped) before
        anything is decompressed, e.g. to skip whole categories cheaply."""
        self.archive = archive
        self.work_dir = work_dir
        self.limits = limits
        self.include = include
        self._counter = 0

    def _tmp(self) -> Path:
        self._counter += 1
        return self.work_dir / f"m{self._counter:06d}.bin"

    def __iter__(self) -> Iterator[Member]:
        self.work_dir.mkdir(parents=True, exist_ok=True)
        budget = _Budget(self.limits)
        try:
            outer = zipfile.ZipFile(self.archive)
        except (zipfile.BadZipFile, OSError) as exc:
            raise ArchiveError(f"not a zip archive: {exc}") from exc
        with outer:
            infos = _check_zip(outer, budget)
            root = self._common_root(infos)
            for info in infos:
                parts = safe_parts(info.filename)[root:]
                if not parts:
                    continue
                if self.include and not self.include((*parts[:-1], strip_suffixes(parts[-1]))):
                    continue
                tmp = self._tmp()
                try:
                    with outer.open(info) as src, tmp.open("wb") as dst:
                        _copy_limited(src, dst, budget)
                except zipfile.BadZipFile as exc:
                    raise ArchiveError(f"corrupt member {info.filename!r}: {exc}") from exc
                yield from self._unwrap(tmp, parts, info.filename, budget, depth=1)

    @staticmethod
    def _common_root(infos: list[zipfile.ZipInfo]) -> int:
        """1 if every member sits under one top-level folder (the export root), else 0."""
        firsts = {safe_parts(i.filename)[0] for i in infos if safe_parts(i.filename)}
        if len(firsts) == 1 and all(len(safe_parts(i.filename)) > 1 for i in infos):
            return 1
        return 0

    def _unwrap(
        self, path: Path, parts: tuple[str, ...], source: str, budget: _Budget, depth: int
    ) -> Iterator[Member]:
        """Yield leaf members from `path`, unwrapping nested zip/gzip. Deletes temp files."""
        try:
            with path.open("rb") as fh:
                magic = fh.read(4)
            logical = (*parts[:-1], strip_suffixes(parts[-1]))
            if magic[:2] == GZIP_MAGIC or magic in (ZIP_MAGIC, ZIP_EMPTY_MAGIC):
                if depth > MAX_DEPTH:
                    raise ArchiveError(f"nesting too deep in {source!r}")
                if magic[:2] == GZIP_MAGIC:
                    out = self._tmp()
                    try:
                        with gzip.open(path, "rb") as src, out.open("wb") as dst:
                            _copy_limited(src, dst, budget)
                    except (OSError, EOFError) as exc:
                        raise ArchiveError(f"corrupt gzip {source!r}: {exc}") from exc
                    yield from self._unwrap(out, logical, source, budget, depth + 1)
                else:
                    yield from self._unwrap_zip(path, logical, source, budget, depth)
            else:
                yield Member(parts=logical, path=path, source=source)
        finally:
            path.unlink(missing_ok=True)

    def _unwrap_zip(
        self, path: Path, logical: tuple[str, ...], source: str, budget: _Budget, depth: int
    ) -> Iterator[Member]:
        try:
            inner = zipfile.ZipFile(path)
        except zipfile.BadZipFile as exc:
            raise ArchiveError(f"corrupt nested zip {source!r}: {exc}") from exc
        with inner:
            infos = _check_zip(inner, budget)
            for info in infos:
                inner_parts = safe_parts(info.filename)
                # One file inside (normal case): keep the outer logical name.
                # Several files: name each by its own base name in the same folder.
                name = logical if len(infos) == 1 else (*logical[:-1], inner_parts[-1])
                out = self._tmp()
                try:
                    with inner.open(info) as src, out.open("wb") as dst:
                        _copy_limited(src, dst, budget)
                except zipfile.BadZipFile as exc:
                    raise ArchiveError(f"corrupt member in {source!r}: {exc}") from exc
                yield from self._unwrap(out, name, f"{source}/{info.filename}", budget, depth + 1)


def read_member_bytes(member: Member, limit: int = 1024 * 1024) -> bytes:
    """Small helper for metadata-sized files."""
    with member.path.open("rb") as fh:
        return fh.read(limit)
