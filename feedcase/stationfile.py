"""CASE station files: read, write (byte-compatible with CASE v2) and merge.

A station file is plain text, ';'-separated, with the header
``sourceId;lon;lat;z;value`` and one line per station, as written by CASE v2
(R ``write.table(..., quote=F, row.names=F, dec=".", sep=";")``).

Numbers are written as R does: 15 significant digits, fixed or scientific
notation, whichever is shorter (fixed on a tie), missing values as ``NA``.
Lines read from an existing file are kept exactly as they were.

Writing is atomic: the file is written as ``<name>.part`` in the same folder and
then renamed, so a reader never sees a half-written file. Nothing goes to /tmp.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Iterable

from . import storage

HEADER = "sourceId;lon;lat;z;value"
FIELDS = ("sourceId", "lon", "lat", "z", "value")


def format_number(x: float | int | None) -> str:
    """Format a number as R's write.table does (15 significant digits, scipen = 0)."""
    if x is None:
        return "NA"
    x = float(x)
    if math.isnan(x):
        return "NA"
    if math.isinf(x):
        return "Inf" if x > 0 else "-Inf"
    if x == 0:
        return "0"
    # shortest representation with at most 15 significant digits
    d = Decimal(f"{x:.15g}").normalize()
    sign, digits, exp = d.as_tuple()
    s = "-" if sign else ""
    mant = "".join(map(str, digits))
    # fixed notation
    point = len(mant) + exp          # position of the decimal point
    if point <= 0:
        fixed = s + "0." + "0" * (-point) + mant
    elif point >= len(mant):
        fixed = s + mant + "0" * (point - len(mant))
    else:
        fixed = s + mant[:point] + "." + mant[point:]
    # scientific notation, R style: 1e-04, 1.5e+05, 1.23e+100
    e = point - 1
    sci_mant = mant[0] + ("." + mant[1:] if len(mant) > 1 else "")
    sci = f"{s}{sci_mant}e{'-' if e < 0 else '+'}{abs(e):02d}"
    return fixed if len(fixed) <= len(sci) else sci


@dataclass(frozen=True)
class Row:
    """One station line, kept as text (exactly as read or as formatted)."""

    sourceId: str
    lon: str
    lat: str
    z: str
    value: str

    @classmethod
    def from_values(cls, source_id: str, lon, lat, z, value) -> "Row":
        """Build a row from numbers (None/NaN → NA), formatted as CASE v2 does."""
        if not source_id or ";" in source_id:
            raise ValueError(f"invalid sourceId {source_id!r}")
        return cls(source_id, format_number(lon), format_number(lat),
                   format_number(z), format_number(value))

    def line(self) -> str:
        return ";".join((self.sourceId, self.lon, self.lat, self.z, self.value))


def read_station_file(path: str | os.PathLike) -> list[Row]:
    """Read a station file. Raises ValueError if the header or a line is wrong.
    An empty file (0 bytes, e.g. some CASE v2 files copied by copyv2) has no stations.
    European streams: the loose file, else the one packed in the zip (feedcase/storage.py)."""
    path = Path(path)
    lines = storage.read_bytes(path).decode("utf-8").splitlines()
    if not lines:
        return []
    if lines[0].strip() != HEADER:
        raise ValueError(f"{path}: header is not '{HEADER}'")
    rows = []
    for n, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        parts = line.split(";")
        if len(parts) != 5:
            raise ValueError(f"{path}:{n}: expected 5 fields, got {len(parts)}")
        rows.append(Row(*(p.strip() for p in parts)))
    return rows


def write_station_file(path: str | os.PathLike, rows: Iterable[Row]) -> bool:
    """Write rows atomically. Returns False (and writes nothing) if there are no rows."""
    rows = list(rows)
    if not rows:
        return False
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    text = HEADER + "\n" + "".join(r.line() + "\n" for r in rows)
    with open(part, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        if not os.environ.get("FEEDCASE_TEST_NO_FSYNC"):   # set only by the tests (tests/conftest.py)
            os.fsync(f.fileno())
    os.replace(part, path)
    return True


@dataclass
class MergeStats:
    """What a merge did: stations kept from the old file, updated, added, unchanged."""

    kept: int = 0
    updated: int = 0
    added: int = 0
    unchanged: int = 0
    written: bool = False

    def __str__(self) -> str:
        return (f"kept {self.kept}, updated {self.updated}, added {self.added}, "
                f"unchanged {self.unchanged}, written {self.written}")


def merge_rows(old: Iterable[Row], new: Iterable[Row]) -> tuple[list[Row], MergeStats]:
    """Merge by sourceId: a station in `new` replaces its old line (newest wins),
    a station only in `old` is kept. Order: old stations in their order, then
    the new ones in the order given."""
    merged: dict[str, Row] = {}
    for r in old:
        merged[r.sourceId] = r
    old_ids = set(merged)
    stats = MergeStats()
    seen_new: set[str] = set()
    for r in new:
        if r.sourceId in seen_new:
            raise ValueError(f"station {r.sourceId} appears twice in the new data")
        seen_new.add(r.sourceId)
        if r.sourceId in old_ids:
            if merged[r.sourceId] == r:
                stats.unchanged += 1
            else:
                stats.updated += 1
        else:
            stats.added += 1
        merged[r.sourceId] = r
    stats.kept = len(old_ids - seen_new)
    return list(merged.values()), stats


def update_station_file(path: str | os.PathLike, new: Iterable[Row]) -> MergeStats:
    """Merge new rows into the file at `path` (created if missing). The file is
    rewritten only if something changed. A packed file (feedcase/storage.py) is merged too: the
    result is a complete loose file, which then wins over the packed one."""
    path = Path(path)
    there = storage.exists(path)
    old = read_station_file(path) if there else []
    rows, stats = merge_rows(old, new)
    if stats.updated or stats.added or not there:
        stats.written = write_station_file(path, rows)
    return stats
