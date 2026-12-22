"""Walk the CSVs of an Export Tool 1 upload safely.

Accepted shapes: the whole outer zip (`root/monitor/out/<Category>_dat.ZIP`, `<Category>_dat/`
folders, per-metric zips inside them), a single `<Category>_dat.ZIP`, and a single ET1 CSV.
The same guards as ET2 apply (app/ingest/archive.py): member names are never used as paths,
unsafe names and symlinks abort, entries/bytes are counted against `Limits`, nesting is bounded.
A category the caller does not want is never decompressed: its zip is skipped by name.
"""

import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from app.ingest.archive import (
    MAX_DEPTH,
    ArchiveError,
    Limits,
    _Budget,
    _check_zip,
    _copy_limited,
    safe_parts,
)

DAT = "_dat"
PREAMBLE_BYTES = 4096


@dataclass(frozen=True)
class Et1File:
    """One CSV. `path` is a temp file valid until the next item.

    category: the nearest `<Category>_dat` container above the file, None if there is none.
    group: the folder or zip between the container and the CSV whose name the CSV stem starts
           with (`LDEV_IOPS` for `LDEVEachOfCU_dat/LDEV_IOPS.ZIP!/LDEV_IOPS/LDEV_IOPS0A.csv`).
    stem: the CSV file name without `.csv`.
    """

    category: str | None
    group: str | None
    stem: str
    path: Path
    source: str  # member path for messages


def _strip_zip(name: str) -> str:
    return name[:-4] if name.lower().endswith(".zip") and len(name) > 4 else name


def _is_dat(name: str) -> bool:
    return name.lower().endswith(DAT) and len(name) > len(DAT)


def classify(parts: tuple[str, ...]) -> tuple[str | None, str | None, str]:
    """(category, group, stem) of a CSV from its logical path (zips as path elements, any
    `.zip` suffix kept or not). Pure; used for files and for skipping before extraction."""
    names = [_strip_zip(p) for p in parts[:-1]]
    leaf = parts[-1]
    stem = leaf[:-4] if leaf.lower().endswith(".csv") else leaf
    dat = max((i for i, n in enumerate(names) if _is_dat(n)), default=None)
    if dat is None:
        return None, None, stem
    category = names[dat][: -len(DAT)]
    group = None
    below = names[dat + 1 :]
    if below and stem.startswith(below[0]) and len(stem) > len(below[0]):
        group = below[0]
    return category, group, stem


def container_category(parts: tuple[str, ...]) -> str | None:
    """Category a zip entry belongs to, decided before it is opened."""
    name = _strip_zip(parts[-1])
    if _is_dat(name):
        return name[: -len(DAT)]
    return classify((*parts, "x.csv"))[0]


class Et1Archive:
    """Iterate the CSVs of an ET1 upload (zip or single CSV)."""

    def __init__(
        self,
        path: Path,
        work_dir: Path,
        limits: Limits,
        include: Callable[[str | None], bool] | None = None,
        keep: bool = False,
    ) -> None:
        """`include(category)` is asked before a category's zip or CSV is decompressed.
        keep=True: CSV temp files are not deleted when the next item is read; the caller owns
        them (to parse several files in one statement) and removes them. Use a fresh work_dir."""
        self.path = path
        self.keep = keep
        self.work_dir = work_dir
        self.limits = limits
        self.include = include or (lambda _c: True)
        self.ignored: list[str] = []  # non-CSV leaves, for warnings
        self._counter = 0

    def _tmp(self) -> Path:
        self._counter += 1
        return self.work_dir / f"e{self._counter:06d}.bin"

    def __iter__(self) -> Iterator[Et1File]:
        self.work_dir.mkdir(parents=True, exist_ok=True)
        budget = _Budget(self.limits)
        if not zipfile.is_zipfile(self.path):
            yield from self._single_csv()
            return
        try:
            outer = zipfile.ZipFile(self.path)
        except (zipfile.BadZipFile, OSError) as exc:
            raise ArchiveError(f"not a zip archive: {exc}") from exc
        with outer:
            yield from self._walk(outer, (), "", budget, depth=0)

    def _single_csv(self) -> Iterator[Et1File]:
        """A bare CSV: its name is line 1 of the preamble (the stored file has a generated name)."""
        with self.path.open("rb") as fh:
            first = fh.read(PREAMBLE_BYTES).split(b"\n", 1)[0]
        name = first.decode("ascii", errors="replace").strip().strip('"')
        parts = safe_parts(name) if name else ()
        if len(parts) != 1 or not name.lower().endswith(".csv"):
            name = self.path.name
        category, group, stem = classify((name,))
        if self.include(category):
            yield Et1File(category, group, stem, self.path, name)

    def _walk(
        self, zf: zipfile.ZipFile, prefix: tuple[str, ...], source: str, budget: _Budget, depth: int
    ) -> Iterator[Et1File]:
        for info in _check_zip(zf, budget):
            parts = (*prefix, *safe_parts(info.filename))
            if not parts:
                continue
            label = f"{source}!/{info.filename}" if source else info.filename
            leaf = parts[-1].lower()
            if leaf.endswith(".zip"):
                if not self.include(container_category(parts)):
                    continue
                if depth >= MAX_DEPTH:
                    raise ArchiveError(f"nesting too deep in {label!r}")
                tmp = self._extract(zf, info, budget, label)
                try:
                    try:
                        inner = zipfile.ZipFile(tmp)
                    except zipfile.BadZipFile as exc:
                        raise ArchiveError(f"corrupt nested zip {label!r}: {exc}") from exc
                    with inner:
                        inner_prefix = (*parts[:-1], _strip_zip(parts[-1]))
                        yield from self._walk(inner, inner_prefix, label, budget, depth + 1)
                finally:
                    tmp.unlink(missing_ok=True)
            elif leaf.endswith(".csv"):
                category, group, stem = classify(parts)
                if not self.include(category):
                    continue
                tmp = self._extract(zf, info, budget, label)
                try:
                    yield Et1File(category, group, stem, tmp, label)
                finally:
                    if not self.keep:
                        tmp.unlink(missing_ok=True)
            else:
                self.ignored.append(label)

    def _extract(
        self, zf: zipfile.ZipFile, info: zipfile.ZipInfo, budget: _Budget, label: str
    ) -> Path:
        tmp = self._tmp()
        try:
            with zf.open(info) as src, tmp.open("wb") as dst:
                _copy_limited(src, dst, budget)
        except zipfile.BadZipFile as exc:
            tmp.unlink(missing_ok=True)
            raise ArchiveError(f"corrupt member {label!r}: {exc}") from exc
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return tmp
