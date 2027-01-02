"""Poland: IMGW-PIB (new in CASE v3, decided 1 Jan 2027; project doc case_v3_poland_design.md).

Live (no key): two JSON services that hold only the newest values. `feedcase imgw-save` (sge/imgw_save.sh, one job per
hour) polls them every 5 minutes and keeps the new values in {root}/run/imgw_live for `keep_days` days; the night job
eu_imgw builds the hours from them (`hourly`). Times are UTC, a stamp is the end of its period:
    TA, UU, FF, DD = value at HH:00; RR_1 = sum of the six 10-minute values H-1:10 .. H:00; FG = highest of the six
    10-minute maximum winds (the gust field is filled only when there is a strong gust); PR = sea-level pressure of
    the synoptic stations (the only source of PR; it also fills TA, UU, FF, DD the 10-minute service lacks).
Telemetry archive: one zip per month since 2008, not validated, ~1 month late; same elements and stamps, no PR
    (its code B00916A is station pressure). A missing file is answered with HTTP 200 and a small page.
Validated archive: hourly `synop` (1966-) and fixed-hour `klimat` (1951-), daily `synop`, `klimat`, `opad` (rain gauges),
    replaced now and then. Daily values, converted to the CASE day definitions (checked 1 Jan 2027 for 1951-2026):
    RR of D+1 = SMDB of D (06->06, dated by the start day); TAX, TAN of D = TMAX, TMIN of D (18->18, end day);
    TAM of D = STD of D (calendar day; mean of 8 readings at synop, of 4 numbers at klimat stations).
    Until 31 Dec 1970 the klimat stations read the evening value at 20 UTC although it is labelled 18, and their TMAX,
    TMIN are 20->20: written at hour 20 and as `TAX_20to20`, `TAN_20to20` (end day).
Status 8 = not measured; 9 = no phenomenon (0 mm); Z = rain of several days (left out, as the total right after days
not measured). Before 2024 the rain files have no row for a dry day: filled with 0 for the months a station reports.
Order: live < telemetry < validated. Station id `IMGW<9-digit code>`; position: where two of the lists live /
kody_stacji / R package `climate` (feedcase/data/imgw_positions.csv) agree, else in this order; height: live,
kody_stacji, DEM. Stations without a position are not written.
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import html
import io
import json
import logging
import math
import os
import re
import shutil
import time
import zipfile
from collections import defaultdict
from pathlib import Path

from ..names import daily_path, hourly_path
from ..stationfile import Row, update_station_file
from .frost import round_case

log = logging.getLogger("feedcase.imgw")

URL = "https://danepubliczne.imgw.pl"
TELE = "datastore/getfiledown/Arch/Telemetria/Meteo"
ARCH = "data/dane_pomiarowo_obserwacyjne/dane_meteorologiczne"
HOUR, DAY, TEN = dt.timedelta(hours=1), dt.timedelta(days=1), dt.timedelta(minutes=10)
HOURLY_CODES = ("TA", "UU", "PR", "FF", "DD", "FG", "RR_1")
DAILY_CODES = ("RR", "TAX", "TAN", "TAM")
DECIMALS = {"TA": 1, "UU": 0, "PR": 1, "FF": 1, "DD": 0, "FG": 1, "RR_1": 1, "RR": 1, "TAX": 1, "TAN": 1, "TAM": 1}
# live 10-minute service: field -> CASE code; the value at HH:00, or from the six values of the hour
AT_HOUR = {"temperatura_powietrza": "TA", "wilgotnosc_wzgledna": "UU", "wiatr_srednia_predkosc": "FF",
           "wiatr_kierunek": "DD"}
SIX = {"wiatr_predkosc_maksymalna": ("FG", max), "opad_10min": ("RR_1", sum)}
SYNOP = {"cisnienie": "PR", "temperatura": "TA", "wilgotnosc_wzgledna": "UU", "predkosc_wiatru": "FF",
         "kierunek_wiatru": "DD"}
# telemetry codes (one file each)
TELEMETRY = {"B00300S": "TA", "B00802A": "UU", "B00702A": "FF", "B00202A": "DD", "B00606S": "RR_1", "B00703A": "FG"}
TELEMETRY_START = (2008, 1)
# validated archive: folder -> (file prefix, CASE code -> column)
TERMS = {"terminowe/klimat": ("k_t", {"TA": "TEMP", "UU": "WLGW", "FF": "FWR"}),        # DKDK is a code, not degrees
         "terminowe/synop": ("s_t", {"TA": "TEMP", "UU": "WLGW", "PR": "PPPM", "FF": "FWR", "DD": "KRWR"})}
DAYS = {"dobowe/opad": ("o_d", {"RR": "SMDB"}),
        "dobowe/klimat": ("k_d", {"RR": "SMDB", "TAX": "TMAX", "TAN": "TMIN", "TAM": "STD"}),
        "dobowe/synop": ("s_d", {"RR": "SMDB", "TAX": "TMAX", "TAN": "TMIN", "TAM": "STD"})}
# Zakopane, Kasprowy Wierch, Sniezka (850-2000 m): PPPM is not sea-level pressure there (659-1596 "hPa" in 1970 and 2008,
# empty in 2026; probably the height of a pressure level) -> no PR
NO_PR = ("349190625", "349190650", "350150510")
OLD_KLIMAT_END = dt.date(1970, 12, 31)                 # evening reading at 20 UTC until this day
POSITIONS = Path(__file__).resolve().parents[1] / "data" / "imgw_positions.csv"


def number(x) -> float | None:
    try:
        v = float(str(x).strip().replace(",", "."))
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def text(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1250", "replace")


def km(a, b) -> float:
    return math.hypot((a[0] - b[0]) * 111.2 * math.cos(math.radians(a[1])), (a[1] - b[1]) * 111.2)


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f"{path.name}.{os.getpid()}.part")
    part.write_bytes(data)
    os.replace(part, path)


def add_counts(summary: dict, part: dict) -> None:
    """Add a part to a summary {path: (station lines, stats)}; several sources write to the same file."""
    for path, (n, stats) in part.items():
        summary[path] = (summary.get(path, (0, None))[0] + n, stats)


def status_value(row: dict, column: str, zero: bool) -> tuple[float | None, str]:
    """Value of an archive row and its status; status 9 = 0 for precipitation, every other status = no value."""
    s = (row.get("W" + column) or "").strip()
    if s == "9" and zero:
        return 0.0, s
    return (number(row.get(column)) if not s else None), s


def rain_days(rows: dict, first: dt.date, last: dt.date, gauge: bool) -> dict:
    """Daily rain of one station. rows {day: (value, status)}. Left out: days not measured and sums over several days
    (status Z). gauge (rain-gauge files): also a total right after days not measured is such a sum, and before 2024
    a day without a row is dry (0 mm) in a month for which the station has rows (IMGW, o_d_format.txt and UWAGA!.txt)."""
    months = {(d.year, d.month) for d in rows}
    out, d, gap = {}, first, False
    while d <= last:
        if d in rows:
            v, s = rows[d]
            if s in ("8", "Z") or v is None:
                gap = s == "8"
            else:
                if not (gauge and gap and v > 0):
                    out[d] = v
                gap = False
        elif gauge and d.year < 2024 and (d.year, d.month) in months:
            out[d], gap = 0.0, False
        else:
            gap = False
        d += DAY
    return out


class Imgw:
    stream = "imgw"

    def __init__(self, cfg, http, dem=None):
        self.cfg, self.http, self.dem = cfg, http, dem
        self.url = cfg.get("imgw", "url", URL).rstrip("/")
        self.raw = Path(cfg.get("imgw", "live_dir", "{root}/run/imgw_live"))
        self.keep_days = int(cfg.get("imgw", "keep_days", 30))
        self.meta = cfg.folder("meta")
        self.no_position: set[str] = set()
        self._ls, self._heads, self._pos = {}, {}, None

    # ---------------------------------------------------------------- positions
    def _live_list(self) -> dict:
        try:
            return json.loads((self.meta / "imgw_live_stations.json").read_text())
        except (OSError, ValueError):
            return {}

    def _kody(self) -> dict:
        """kody_stacji.csv of the telemetry archive (coordinates in degrees minutes seconds); the last good copy is kept."""
        copy, data = self.meta / "imgw_kody_stacji.csv", None
        try:
            fresh = time.time() - copy.stat().st_mtime < 20 * 3600
        except OSError:
            fresh = False
        if not fresh:
            try:
                r = self.http.get(f"{self.url}/{TELE}/kody_stacji.csv")
                if r.status_code == 200 and b";" in r.content[:200]:
                    data = r.content
                    write_atomic(copy, data)
            except Exception as exc:
                log.warning("imgw: kody_stacji.csv not read (%s), the saved copy is used", exc)
        if data is None:
            try:
                data = copy.read_bytes()
            except OSError:
                return {}
        out = {}
        for v in csv.reader(io.StringIO(text(data)), delimiter=";"):
            dms = [re.findall(r"\d+", x) for x in v[5:7]]
            if len(v) >= 8 and v[1].strip().isdigit() and [len(x) for x in dms] == [3, 3]:
                lat, lon = (int(a) + int(b) / 60 + int(c) / 3600 for a, b, c in dms)
                out[v[1].strip()] = (lon, lat, number(v[7]))
        return out

    def positions(self) -> dict[str, tuple]:
        """code -> (lon, lat, z or None)."""
        if self._pos is None:
            lists = [{s: tuple(p) for s, p in self._live_list().items()}, self._kody()]
            with open(POSITIONS, encoding="utf-8") as f:
                f.readline()                           # where the list comes from
                lists.append({r["id"]: (float(r["lon"]), float(r["lat"]), None) for r in csv.DictReader(f, delimiter=";")})
            self._pos = {}
            for s in set().union(*lists):
                ps = [l[s] for l in lists if s in l and None not in l[s][:2]]
                if not ps:
                    continue
                best = next((p for i, p in enumerate(ps) if any(km(p, o) < 2 for j, o in enumerate(ps) if j != i)), ps[0])
                z = next((l[s][2] for l in lists if s in l and l[s][2] is not None), None)
                self._pos[s] = (round(best[0], 5), round(best[1], 5), z)
        return self._pos

    def _write(self, values: dict, path_of) -> dict:
        """values {(code, when[, window]): {station: value}} -> station files."""
        pos, summary, z = self.positions(), {}, {}
        for key, by in sorted(values.items(), key=lambda kv: (str(kv[0][1]), kv[0][0])):
            rows = []
            for s, v in sorted(by.items()):
                if s not in pos:
                    self.no_position.add(s)
                    continue
                lon, lat, h = pos[s]
                if h is None:
                    if s not in z:
                        z[s] = self.dem.elevation(lat, lon) if self.dem is not None else None
                    h = z[s]
                rows.append(Row.from_values(f"IMGW{s}", lon, lat, h, round_case(v, DECIMALS[key[0]])))
            if rows:
                path = path_of(self.cfg, self.stream, *key)
                summary[str(path)] = (len(rows), update_station_file(path, rows))
        return summary

    # ---------------------------------------------------------------- live: saving
    def save(self, minutes: float = 65, every: float = 300, clock=None, sleep=time.sleep, tick=time.monotonic) -> int:
        """Poll both services for `minutes`; values not seen before in this run go to one small file per poll.
        Returns the number of good polls. Every poll stands alone: an interruption loses only what it covers."""
        clock = clock or (lambda: dt.datetime.now(dt.timezone.utc).replace(tzinfo=None))
        self.clean(clock())
        seen, good, t0, k = set(), 0, tick(), 0
        while True:
            now, out = clock(), {"m": [], "s": []}
            for kind in ("meteo", "synop"):
                try:
                    r = self.http.get(f"{self.url}/api/data/{kind}")
                    recs = r.json() if r.status_code == 200 else None
                    if not isinstance(recs, list) or not recs:
                        raise ValueError(f"HTTP {r.status_code}, no stations")
                    self._new_values(kind, recs, seen, out)
                    good += 1
                except Exception as exc:               # the next poll is 5 minutes away
                    log.warning("imgw-save %s: %s", kind, exc)
            if out["m"] or out["s"]:
                path = self.raw / f"{now:%Y%m%d}" / f"imgw_{now:%Y%m%dT%H%M%S}.json.gz"
                write_atomic(path, gzip.compress(json.dumps(out, separators=(",", ":")).encode(), 6))
                log.info("imgw-save: %d + %d new values", len(out["m"]), len(out["s"]))
            k += 1
            wait = t0 + k * every - tick()
            if k * every > minutes * 60:
                return good
            sleep(max(0.0, wait))

    def _new_values(self, kind, recs, seen, out):
        if kind == "synop":
            for r in recs:
                key = (r.get("id_stacji"), r.get("data_pomiaru"), r.get("godzina_pomiaru"))
                new = [number(r.get(f)) for f in SYNOP]
                if None not in key and (key, tuple(new)) not in seen:      # a corrected value is new, too
                    seen.add((key, tuple(new)))
                    out["s"].append([*key, *new])
            return
        for r in recs:
            sid = r.get("kod_stacji")
            for f in (*AT_HOUR, *SIX):
                stamp, v = r.get(f + "_data"), number(r.get(f))
                if sid and stamp and v is not None and (sid, f, stamp, v) not in seen:
                    seen.add((sid, f, stamp, v))
                    out["m"].append([sid, f, stamp, v])
        known = self._live_list()
        now = {r["kod_stacji"]: [number(r.get("lon")), number(r.get("lat")), number(r.get("wysokosc_npm"))]
               for r in recs if r.get("kod_stacji")}
        now = {s: p for s, p in now.items() if None not in p[:2]}
        if any(known.get(s) != p for s, p in now.items()):                 # closed stations stay in the list
            write_atomic(self.meta / "imgw_live_stations.json", json.dumps({**known, **now}).encode())

    def clean(self, now: dt.datetime) -> None:
        """Remove saved replies older than keep_days."""
        limit = f"{now - dt.timedelta(days=self.keep_days):%Y%m%d}"
        for d in self.raw.glob("[0-9]" * 8):
            if d.name < limit:
                shutil.rmtree(d, ignore_errors=True)

    # ---------------------------------------------------------------- live: hours
    def check_saver(self, now: dt.datetime, hours: float = 3) -> dict:
        """Error if nothing was saved in the last hours: then the saver does not run, or IMGW does not answer."""
        names = [p.name for d in (now.date(), (now - DAY).date()) for p in (self.raw / f"{d:%Y%m%d}").glob("imgw_*.json.gz")]
        if not names or max(names) < f"imgw_{now - dt.timedelta(hours=hours):%Y%m%dT%H%M%S}":
            raise RuntimeError(f"imgw-save: nothing saved in the last {hours:.0f} h (newest: {max(names, default='none')})")
        return {}

    def hourly(self, a: dt.datetime, b: dt.datetime, codes=HOURLY_CODES) -> dict:
        """Hours a..b from the saved replies. No reply at all since a = error (the saver does not run)."""
        at, six, syn, n = defaultdict(dict), defaultdict(dict), defaultdict(dict), 0
        d = a.date()
        while d <= (b + 6 * HOUR).date():
            for p in sorted((self.raw / f"{d:%Y%m%d}").glob("imgw_*.json.gz")):
                try:
                    data = json.loads(gzip.decompress(p.read_bytes()))
                except (OSError, EOFError, ValueError) as exc:
                    log.warning("imgw: %s not read: %s", p.name, exc)
                    continue
                n += 1
                for sid, f, stamp, v in data["m"]:
                    t = dt.datetime.fromisoformat(stamp)
                    if f in AT_HOUR:
                        if t.minute == 0 and a <= t <= b:
                            at[(AT_HOUR[f], t)][sid] = v
                    elif a - HOUR < t <= b:
                        six[(f, sid)][t] = v
                for wmo, day, hh, *vals in data["s"]:
                    t = dt.datetime.fromisoformat(day) + int(hh) * HOUR
                    if a <= t <= b:
                        for code, v in zip(SYNOP.values(), vals):
                            if v is not None:
                                syn[(code, t)][wmo[-3:]] = v
            d += DAY
        if not n:
            raise RuntimeError(f"no saved replies since {a:%Y-%m-%d} in {self.raw}: does imgw_save.sh run?")
        for (f, sid), by in six.items():
            code, fun = SIX[f]
            for h in {(t + HOUR - dt.timedelta(minutes=1)).replace(minute=0) for t in by}:
                x = [by.get(h - k * TEN) for k in range(6)]
                if a <= h <= b and None not in x:
                    at[(code, h)][sid] = fun(x)
        # synoptic stations: code 3xxxxxNNN = WMO number 12NNN
        wmo = {s[-3:]: s for s in self._live_list() if s.startswith("3")}
        for key, by in syn.items():
            for w, v in by.items():
                if w in wmo:
                    at[key].setdefault(wmo[w], v)
        return self._write({k: v for k, v in at.items() if k[0] in codes}, hourly_path)

    # ---------------------------------------------------------------- telemetry archive
    def telemetry_zip(self, y: int, m: int) -> bytes | None:
        """The zip of a month, None if it is not there (yet)."""
        for ext in ("zip", "ZIP"):
            r = self.http.get(f"{self.url}/{TELE}/{y}/Meteo_{y}-{m:02d}.{ext}")
            if r.status_code == 200 and r.content[:2] == b"PK":
                return r.content
        return None

    @staticmethod
    def read_telemetry(data: bytes, codes=HOURLY_CODES) -> dict:
        """{(code, hour): {station: value}} of a monthly zip."""
        values, z = defaultdict(dict), zipfile.ZipFile(io.BytesIO(data))
        times = {}
        for name in sorted(z.namelist()):
            m = re.search(r"(B\d{5}[A-Z])[^/]*$", name)
            code = TELEMETRY.get(m.group(1)) if m else None
            if code is None or code not in codes:
                continue
            six = defaultdict(list)
            with z.open(name) as f:
                for line in f:
                    v = line.removeprefix(b"\xef\xbb\xbf").split(b";")       # old files start with a BOM
                    if len(v) < 4 or (code != "FG" and v[2][14:16] != b"00"):
                        continue
                    x = number(v[3].decode("latin-1"))
                    if x is None:
                        continue
                    t = times.get(v[2])
                    if t is None:
                        t = times[v[2]] = dt.datetime.strptime(v[2].decode("latin-1").strip()[:16], "%Y-%m-%d %H:%M")
                    sid = v[0].decode("latin-1").strip()
                    if code == "FG":
                        h = t if t.minute == 0 else t.replace(minute=0) + HOUR
                        six[(sid, h)].append(x)
                    else:
                        values[(code, t)][sid] = x
            for (sid, h), x in six.items():
                if len(x) >= 6:
                    values[("FG", h)][sid] = max(x)
        return values

    def telemetry(self, y: int, m: int, lo=None, hi=None, codes=HOURLY_CODES) -> dict | None:
        """Hourly files of a month from the telemetry archive; None if the month is not there."""
        data = self.telemetry_zip(y, m)
        if data is None:
            return None
        values = self.read_telemetry(data, codes)
        return self._write({k: v for k, v in values.items() if (lo is None or lo <= k[1]) and (hi is None or k[1] <= hi)},
                           hourly_path)

    # ---------------------------------------------------------------- validated archive
    def listing(self, path: str) -> dict[str, str]:
        """Names in a folder of the archive -> "date size" of the listing (only to see that a file was replaced)."""
        if path not in self._ls:
            r = self.http.get(f"{self.url}/{ARCH}/{path}/")
            if r.status_code != 200:
                raise RuntimeError(f"IMGW archive: no folder {path} (HTTP {r.status_code})")
            out = {}
            for m in re.finditer(r'href="([^"?/][^"]*)"(.*?)(?=href="|\Z)', text(r.content), re.S):
                date = re.search(r"\d{4}-\d\d-\d\d \d\d:\d\d", m.group(2))
                size = re.search(r">\s*([\d.]+[KMG]?)\s*<", m.group(2)[date.end():] if date else "")
                out[html.unescape(m.group(1))] = f"{date.group(0) if date else ''} {size.group(1) if size else ''}".strip()
            self._ls[path] = out
        return self._ls[path]

    def year_files(self, path: str, y: int) -> dict[str, str]:
        """zip files (path below the archive -> listing stamp) that hold year y."""
        for f in self.listing(path):
            k = re.fullmatch(r"(\d{4})(?:_(\d{4}))?/", f)
            if k and int(k[1]) <= y <= int(k[2] or k[1]):
                folder = f"{path}/{f.strip('/')}"
                out = {}
                for n, stamp in self.listing(folder).items():
                    block = re.match(r"(\d{4})_(\d{4})_", n)           # 1966_1970_100_s.zip: station 100, five years
                    if n.lower().endswith(".zip") and (int(block[1]) <= y <= int(block[2]) if block else n.startswith(f"{y}_")):
                        out[f"{folder}/{n}"] = stamp
                return out
        return {}

    def _columns(self, path: str, pre: str) -> list[list[str]]:
        """Column names: from the header file, and from the format text in case they do not fit."""
        if path not in self._heads:
            heads = []
            for f in self.listing(path):
                if f.startswith(pre + "_nag"):
                    line = text(self.http.get(f"{self.url}/{ARCH}/{path}/{f}").content).strip().splitlines()[0]
                    heads.append([c.strip().strip('"') for c in next(csv.reader([line], delimiter=";" if ";" in line else ","))])
            r = self.http.get(f"{self.url}/{ARCH}/{path}/{pre}_format.txt")
            if r.status_code == 200:
                heads.append(re.findall(r"^\s*([A-Z][A-Z0-9]{1,5})(?=\s)", text(r.content), re.M))
            self._heads[path] = heads
        return self._heads[path]

    def rows(self, path: str, pre: str, files, years=None):
        """Rows (dict with the columns wanted) of the zip files."""
        table = (TERMS.get(path) or DAYS[path])[1]
        want = ["NSP", "ROK", "MC", "DZ", "GG"] + [w + c for c in table.values() for w in ("", "W")]
        for f in files:
            r = self.http.get(f"{self.url}/{ARCH}/{f}")
            if r.status_code != 200 or r.content[:2] != b"PK":
                raise RuntimeError(f"IMGW archive: {f}: no zip file (HTTP {r.status_code})")
            z = zipfile.ZipFile(io.BytesIO(r.content))
            for name in z.namelist():
                base = name.rsplit("/", 1)[-1].lower()
                if not base.startswith(pre + "_") or base.startswith(pre + "_t"):      # k_d_t_, s_d_t_: other means
                    continue
                ix = None
                for v in csv.reader(io.StringIO(text(z.read(name)))):
                    if len(v) < 5:
                        continue
                    if ix is None or ix[0] != len(v):
                        h = next((h for h in self._columns(path, pre) if len(h) == len(v)), None)
                        if h is None:
                            raise RuntimeError(f"IMGW archive: {f}: {len(v)} columns, not as in the header file")
                        ix = (len(v), [(c, h.index(c)) for c in want if c in h])
                    row = {c: v[i] for c, i in ix[1]}
                    if not row["ROK"].strip().isdigit():       # column names (rain gauges August 2025: kansp, dorok ...)
                        if all(x.strip().lower().endswith(c.lower()) for c, x in row.items()):
                            continue
                        raise RuntimeError(f"IMGW archive: {f}: line not understood: {','.join(v)[:200]}")
                    if years is None or int(row["ROK"]) in years:
                        yield row

    def terms(self, path: str, files, years=None, codes=HOURLY_CODES) -> dict:
        """{(code, hour): {station: value}} from the hourly (synop) or fixed-hour (klimat) files."""
        pre, table = TERMS[path]
        values = defaultdict(dict)
        for r in self.rows(path, pre, files, years):
            day = dt.date(int(r["ROK"]), int(r["MC"]), int(r["DZ"]))
            h = int(r["GG"])
            if path.endswith("klimat") and h == 18 and day <= OLD_KLIMAT_END:
                h = 20
            t = dt.datetime.combine(day, dt.time()) + h * HOUR
            for code, col in table.items():
                if code not in codes:
                    continue
                v, _ = status_value(r, col, False)
                if v is None or (code == "DD" and v > 360) or (
                        code == "PR" and (v <= 0 or r["NSP"].strip() in NO_PR)):       # 999 = variable wind
                    continue
                values[(code, t)][r["NSP"].strip()] = v
        return values

    def days(self, path: str, files, years=None, codes=DAILY_CODES) -> dict:
        """{(code, CASE day[, window]): {station: value}} from the official daily files."""
        pre, table = DAYS[path]
        values, rain = defaultdict(dict), defaultdict(dict)
        for r in self.rows(path, pre, files, years):
            sid, day = r["NSP"].strip(), dt.date(int(r["ROK"]), int(r["MC"]), int(r["DZ"]))
            for code, col in table.items():
                if code == "RR":
                    rain[sid][day] = status_value(r, col, True)
                elif code in codes:
                    v, _ = status_value(r, col, False)
                    if v is not None:
                        old = path.endswith("klimat") and day <= OLD_KLIMAT_END and code in ("TAX", "TAN")
                        values[(code, day, "20to20") if old else (code, day)][sid] = v
        if "RR" in codes:
            for sid, by in rain.items():
                last = (max(by).replace(day=1) + 32 * DAY).replace(day=1) - DAY
                for day, v in rain_days(by, min(by).replace(day=1), last, path.endswith("opad")).items():
                    values[("RR", day + DAY)][sid] = v
        return values

    # ---------------------------------------------------------------- every night: what is new in the archives
    def _state(self) -> Path:
        return self.cfg.folder("run") / "imgw_archive.json"

    def archive(self, now: dt.datetime, after=lambda part: None) -> dict:
        """Telemetry months that appeared and validated files that appeared or were replaced since the last good
        round (this and last year's folders; at first: since [imgw] archive_since). Each part is noted as done only after
        its files are written and `after(files)` (window and monthly files, feedcase/cycle.py) has run, so an
        interrupted round goes on the next night. Errors are raised at the end, or after three of them."""
        since = str(self.cfg.get("imgw", "archive_since", "2026-12-01"))
        try:
            done = json.loads(self._state().read_text())
        except (OSError, ValueError):
            done = {}

        def note(new: dict):
            done.update(new)
            write_atomic(self._state(), json.dumps(done, indent=0, sort_keys=True).encode())
        summary, failed, again = {}, [], set()
        y, m = int(since[:4]), int(since[5:7])
        while (y, m) < (now.year, now.month) and len(failed) < 3:
            key = f"telemetry {y}-{m:02d}"
            if key not in done:
                try:
                    got = self.telemetry(y, m)
                    if got is not None:
                        after(got)
                        add_counts(summary, got)
                        note({key: f"{now:%Y-%m-%d}"})
                        again.add(f"{y}_{m:02d}_")          # validated values of that month once more, they win
                        log.info("imgw: telemetry %d-%02d: %d files", y, m, len(got))
                except Exception as exc:
                    log.warning("imgw %s: %s", key, exc)
                    failed.append(key)
            y, m = (y, m + 1) if m < 12 else (y + 1, 1)
        for path in (*TERMS, *DAYS):
            for year in (now.year - 1, now.year):
                if len(failed) >= 3:                       # IMGW is down: do not wait for every file
                    break
                try:
                    files = self.year_files(path, year)
                    if "" in files.values():
                        raise RuntimeError("no dates in the listing")
                    todo = {f: s for f, s in files.items() if s[:10] >= since
                            and (done.get(f) != s or (path in TERMS and any(f.rsplit("/", 1)[-1].startswith(a) for a in again)))}
                    if not todo:
                        continue
                    got = (self._write(self.terms(path, todo), hourly_path) if path in TERMS
                           else self._write(self.days(path, todo), daily_path))
                    after(got)
                    add_counts(summary, got)
                    note(todo)
                    log.info("imgw: %s %d: %d new or replaced files", path, year, len(todo))
                except Exception as exc:
                    log.warning("imgw %s %d: %s", path, year, exc)
                    failed.append(f"{path} {year}")
        self._say_no_position()
        if failed:
            raise RuntimeError(f"IMGW archive, tried again next night: {', '.join(failed)}")
        return summary

    def _say_no_position(self):
        if self.no_position:
            log.warning("imgw: %d stations without a position, not written: %s", len(self.no_position),
                        " ".join(sorted(self.no_position)[:20]))

    # ---------------------------------------------------------------- history, by hand
    def history(self, kind: str, lo: dt.date, hi: dt.date, codes=None, say=log.info) -> dict:
        """IMGW days lo..hi from the archives, year by year (daily: the rain of the last day is the CASE RR of the next
        day). Hourly: telemetry first, then the validated values, which win. Any failure stops the run."""
        summary = {}
        for y in range(lo.year, hi.year + 1):
            part = {}
            a, b = max(lo, dt.date(y, 1, 1)), min(hi, dt.date(y, 12, 31))
            if kind == "hourly":
                t0, t1 = dt.datetime.combine(a, dt.time()), dt.datetime.combine(b, dt.time(23))
                for m in range(a.month, b.month + 1):
                    if (y, m) >= TELEMETRY_START:
                        got = self.telemetry(y, m, t0, t1, codes or HOURLY_CODES)
                        if got is None:
                            log.warning("imgw: no telemetry for %d-%02d", y, m)
                        add_counts(part, got or {})
            for path in (TERMS if kind == "hourly" else DAYS):
                try:
                    files = self.year_files(path, y)
                except RuntimeError:
                    files = {}
                if not files:
                    log.warning("imgw: %s has no files for %d", path, y)
                    continue
                if kind == "hourly":
                    values = self.terms(path, files, {y}, codes or HOURLY_CODES)
                    values = {k: v for k, v in values.items() if t0 <= k[1] <= t1}
                    add_counts(part, self._write(values, hourly_path))
                else:
                    values = self.days(path, files, {y}, codes or DAILY_CODES)
                    values = {k: v for k, v in values.items() if a <= (k[1] - DAY if k[0] == "RR" else k[1]) <= b}
                    add_counts(part, self._write(values, daily_path))
            say(f"{y}: {len(part)} files, {sum(n for n, _ in part.values())} station lines")
            summary.update(part)
        self._say_no_position()
        return summary


def make_imgw(cfg, http, dem=None) -> Imgw:
    return Imgw(cfg, http, dem)
