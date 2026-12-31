"""Station files of the European streams: loose text files, or the same files inside a zip.

Closed periods of {root}/eu/<nation>/raw are packed by `feedcase eu-pack` (feedcase/eupack.py):

    raw/hour01/%Y/<nation>_hour01_%Y%m.zip    one per month (any other sub-daily folder: the same)
    raw/day/<nation>_day_%Y.zip               one per year
    raw/month                                 never packed

A member is the original file, byte for byte, named by its path below raw/<kind>
(2026/11/03/dwd_Germany_TA_2026110312.txt), so `unzip` run in raw/<kind> restores the tree.

The rest of feedcase keeps using the path of the loose file; the functions here look for the loose file
first and then in the zip that covers it. So a loose file always wins (it is the newer one: every
rewrite merges with the packed version, stationfile.update_station_file). Paths outside eu/ are plain files.
"""

from __future__ import annotations

import re
import threading
import zipfile
from collections import OrderedDict, defaultdict
from pathlib import Path

YEARLY = ("day",)          # one zip per year
NEVER = ("month",)         # not packed
_FOLDER = re.compile(r"^(?P<base>.*/eu/(?P<nation>[^/]+)/raw/(?P<kind>[^/]+))/(?P<rel>(?P<y>\d{4})/(?P<m>\d\d)/\d\d)$")
_MAX_OPEN = 6


def zip_path(base: Path, nation: str, kind: str, year: int, month: int | None) -> Path:
    """The zip of a period; base = .../eu/<nation>/raw/<kind>."""
    if kind in YEARLY:
        return Path(base) / f"{nation}_{kind}_{year:04d}.zip"
    return Path(base) / f"{year:04d}" / f"{nation}_{kind}_{year:04d}{month:02d}.zip"


def _locate(folder: Path) -> tuple[Path, str] | None:
    """(zip, folder inside the zip) for a day folder of a European stream, else None."""
    m = _FOLDER.match(Path(folder).as_posix())
    if not m or m["kind"] in NEVER:
        return None
    return zip_path(Path(m["base"]), m["nation"], m["kind"], int(m["y"]), int(m["m"])), m["rel"]


class _Open:
    """An open zip with its table of contents."""

    def __init__(self, path: Path):
        self.zip = zipfile.ZipFile(path)
        self.names = set(self.zip.namelist())
        self.by_folder = defaultdict(list)
        for n in self.names:
            folder, _, name = n.rpartition("/")
            self.by_folder[folder].append(name)


_open: OrderedDict[str, tuple[tuple, _Open]] = OrderedDict()
_lock = threading.Lock()


def _archive(path: Path) -> _Open | None:
    """The zip at `path` (kept open; opened again when it was replaced), None if there is none."""
    key = str(path)
    with _lock:
        try:
            st = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            _open.pop(key, None)
            return None
        sig = (st.st_ino, st.st_size, st.st_mtime_ns)
        hit = _open.get(key)
        if hit and hit[0] == sig:
            _open.move_to_end(key)
            return hit[1]
        arc = _Open(path)
        _open[key] = (sig, arc)
        _open.move_to_end(key)
        while len(_open) > _MAX_OPEN:
            _open.popitem(last=False)     # closed when its last user drops it
        return arc


def _packed(path: Path) -> tuple[_Open, str] | None:
    where = _locate(path.parent)
    if where is None:
        return None
    arc = _archive(where[0])
    member = f"{where[1]}/{path.name}"
    return (arc, member) if arc is not None and member in arc.names else None


def exists(path) -> bool:
    """Is the station file there, loose or packed?"""
    path = Path(path)
    return path.is_file() or _packed(path) is not None


def read_bytes(path) -> bytes:
    """Content of a station file, loose or packed; FileNotFoundError if it is in neither."""
    path = Path(path)
    try:
        return path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        hit = _packed(path)
        if hit is None:
            raise FileNotFoundError(f"no such station file (loose or packed): {path}") from None
        return hit[0].zip.read(hit[1])


def list_files(folder, suffix: str = ".txt") -> list[Path]:
    """Paths of the station files of a day folder, loose or packed, sorted (each once)."""
    folder = Path(folder)
    names = {p.name for p in folder.glob(f"*{suffix}")} if folder.is_dir() else set()
    where = _locate(folder)
    arc = _archive(where[0]) if where else None
    if arc is not None:
        names.update(n for n in arc.by_folder.get(where[1], ()) if n.endswith(suffix))
    return [folder / n for n in sorted(names)]
