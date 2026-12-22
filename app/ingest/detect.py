"""Which export tool wrote an upload.

ET2 (Export Tool 2): `export_metadata.*`, or metric files holding a long CSV `"Date","Time","ID",…`.
ET1 (Export Tool 1): `<Category>_dat.ZIP` / `<Category>_dat/` entries, or a CSV whose second line
starts with `Serial number :`. Names decide first; only when they do not, the first lines of the
first metric file are read (through ExportArchive, so the extraction limits apply).
"""

import zipfile
from pathlib import Path, PurePosixPath

from app.ingest.archive import ArchiveError, ExportArchive, Limits, safe_parts

AUTO, ET1, ET2 = "auto", "et1", "et2"
FORMATS = (AUTO, ET1, ET2)
LABELS = {ET1: "Export Tool 1", ET2: "Export Tool 2"}
PEEK_BYTES = 4096
MAX_LISTED = 10

MIXED = "Archive contains both ET1 and ET2 data; upload them separately"
NOT_ET1 = "Archive does not look like Export Tool 1 (no *_dat entries)"
NOT_ET2 = "Archive does not look like Export Tool 2 (no export_metadata or metric files)"


class FormatError(Exception):
    """The upload's format is unknown, mixed, or not the one that was asked for."""


def check_format(value: str | None) -> str:
    """Normalize a user-supplied format ('' / None = auto). Raises ValueError if unknown."""
    fmt = (value or AUTO).strip().lower()
    if fmt not in FORMATS:
        raise ValueError(f"format must be one of {', '.join(FORMATS)}")
    return fmt


def _is_dat(name: str) -> bool:
    low = name.lower()
    return low.endswith("_dat") or low.endswith("_dat.zip")


def _name_signals(names: list[str]) -> tuple[bool, bool]:
    """(et1, et2) from entry names alone."""
    et1 = et2 = False
    for name in names:
        parts = PurePosixPath(name.replace("\\", "/")).parts
        if any(_is_dat(p) for p in parts):
            et1 = True
        leaf = parts[-1].lower() if parts else ""
        if leaf.startswith("export_metadata.") or leaf.endswith(".zip.gz"):
            et2 = True
    return et1, et2


def _head_signal(head: bytes) -> str | None:
    lines = head.decode("utf-8-sig", errors="replace").splitlines()
    if lines and lines[0].replace('"', "").replace(" ", "").startswith("Date,Time,ID"):
        return ET2
    if len(lines) > 1 and lines[1].strip().strip('"').startswith("Serial number :"):
        return ET1
    return None


def _peek(path: Path, work_dir: Path, limits: Limits) -> str | None:
    """Signal from the first readable metric file of a zip."""
    for member in ExportArchive(path, work_dir / "detect", limits):
        with member.path.open("rb") as fh:
            signal = _head_signal(fh.read(PEEK_BYTES))
        if signal:
            return signal
        # A non-metric leaf (readme, empty file): look at the next one, still within limits.
    return None


def detect(path: Path, work_dir: Path, limits: Limits, requested: str = AUTO) -> str:
    """Return `et1` or `et2` for the upload at `path` (a zip, or a single CSV).

    `requested` = et1/et2 skips the choice but still checks the upload has that format's
    signal; it never falls back to the other format. Raises FormatError or ArchiveError.
    """
    requested = check_format(requested)
    if not zipfile.is_zipfile(path):
        # Outside a zip only a single ET1 CSV is accepted; anything else is not an archive.
        with path.open("rb") as fh:
            if _head_signal(fh.read(PEEK_BYTES)) != ET1:
                raise ArchiveError("not a zip archive or an Export Tool 1 CSV")
        if requested == ET2:
            raise FormatError(NOT_ET2)
        return ET1
    else:
        try:
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()
        except (zipfile.BadZipFile, OSError) as exc:
            raise ArchiveError(f"not a zip archive: {exc}") from exc
        for name in names:
            safe_parts(name)  # reject unsafe names before reporting them in a message
        et1, et2 = _name_signals(names)
        if not (et1 or et2):
            signal = _peek(path, work_dir, limits)
            et1, et2 = signal == ET1, signal == ET2
        listing = sorted({safe_parts(n)[0] for n in names if safe_parts(n)})

    if requested == ET1:
        if not et1:
            raise FormatError(NOT_ET1)
        return ET1
    if requested == ET2:
        if not et2:
            raise FormatError(NOT_ET2)
        return ET2
    if et1 and et2:
        raise FormatError(MIXED)
    if et1:
        return ET1
    if et2:
        return ET2
    shown = ", ".join(listing[:MAX_LISTED]) + (", …" if len(listing) > MAX_LISTED else "")
    raise FormatError(f"Unknown export format (top-level entries: {shown or 'none'})")
