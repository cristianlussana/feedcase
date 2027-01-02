"""Netherlands: KNMI Data Platform, Open Data API (new in CASE v3, decided 2 Jan 2027; project doc
case_v3_netherlands_design.md). Free key ([knmi] credentials, apikey = "..."), 1000 API requests per hour; one file = one
API request + one download from a temporary address, for which no key is needed.

Every file holds all stations at one time. Times are UTC and mark the END of the interval INSIDE the file; the file name
has the start for hourly and daily files but the end for 10-minute files -> the time inside is used (checked 2 Jan 2027).
10-minute files (2012-, complete ~15 minutes after the stamp, not validated):
    FF, DD = ff, dd at HH:00; FG, TAX_1, TAN_1 = highest gff, highest tx, lowest tn of the six values H-1:10 .. H:00;
    TA = ta (three stations: t10), UU = rh (rh10), PR = pp (sea level), RR_1 = R1H at HH:00.
Hourly files, unvalidated (~04:30 UTC, for the day before) and validated (1951-, mostly the next morning, changed for days
    or weeks): TA = T, UU = U, PR = P, RR_1 = RH, FF, DD, FG = FX. Wind is rounded to whole m/s and 10 degrees there.
-> Each source is the main one for some elements (MAIN) and only fills stations missing in the file for the others, so the
   order in which files arrive does not matter: wind and hourly extremes from the 10-minute files, the rest from the hourly.
Daily files (validated first): TAM of D = TG of D (00-24 UTC). TN, TX and RH are 00-24 UTC too: not CASE, not used.
Volunteer rain gauges (text, one file a day at 18:37 UTC, 2015-07-): 08->08 UTC in 0.1 mm dated by the end day
    -> RR_08to08, kept apart from RR; positions in whole km of the Dutch grid, height from the DEM.
Ids: `KNMI<last five digits of the WIGOS id>`, gauges `KNMIN<number>`. North Sea platforms yes, Caribbean no ([knmi] bbox).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
import re
import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import netCDF4
import numpy as np

from .. import storage
from ..http import HttpError
from ..names import daily_path, hourly_path
from ..stationfile import Row, read_station_file, update_station_file
from .frost import round_case

log = logging.getLogger("feedcase.knmi")

API = "https://api.dataplatform.knmi.nl/open-data/v1/datasets"
HOUR, DAY, TEN = dt.timedelta(hours=1), dt.timedelta(days=1), dt.timedelta(minutes=10)
# kind -> (data set, version, file name before the date)
SETS = {"10min": ("10-minute-in-situ-meteorological-observations", "1.0", "KMDS__OPER_P___10M_OBS_L2_"),
        "hourly": ("hourly-in-situ-meteorological-observations", "1.0", "hourly-observations-"),
        "hourly-validated": ("hourly-in-situ-meteorological-observations-validated", "1.0", "hourly-observations-validated-"),
        "daily": ("daily-in-situ-meteorological-observations", "1.0", "daily-observations-"),
        "daily-validated": ("daily-in-situ-meteorological-observations-validated", "1.0", "daily-observations-validated-"),
        "gauges": ("KNMI_precipsum24h_unvalidated", "1", "regensom_")}
DECIMALS = {"TA": 1, "UU": 0, "PR": 1, "FF": 1, "DD": 0, "FG": 1, "RR_1": 1, "TAX_1": 1, "TAN_1": 1}
# 10-minute files: value at HH:00 (first variable that has one), or from the six values of the hour
AT_HOUR = {"TA": ("ta", "t10"), "UU": ("rh", "rh10"), "PR": ("pp",), "FF": ("ff",), "DD": ("dd",), "RR_1": ("R1H",)}
SIX = {"FG": ("gff", max), "TAX_1": ("tx", max), "TAN_1": ("tn", min)}
HOURLY = {"TA": "T", "UU": "U", "PR": "P", "RR_1": "RH", "FF": "FF", "DD": "DD", "FG": "FX"}
MAIN = {"10min": ("FF", "DD", "FG", "TAX_1", "TAN_1"), "hourly": ("TA", "UU", "PR", "RR_1")}
GAUGE_WINDOW = "08to08"
GAUGE_LINE = re.compile(r"\s*(\d+),(.*),\s*(-?\d+),\s*(-?\d+),\s*(\d{8}),\s*(-?\d*)\s*,\s*(-?\d*)\s*,?\s*")
PAGE = 1000


class KnmiError(RuntimeError):
    pass


def name_time(name: str) -> dt.datetime:
    """Date (and hour, minute) in a file name."""
    m = re.search(r"(\d{8})-?(\d{2})?(\d{2})?(?!\d)", name)
    if not m:
        raise KnmiError(f"no date in the file name {name!r}")
    return dt.datetime.strptime(m[1] + (m[2] or "00") + (m[3] or "00"), "%Y%m%d%H%M")


def rd_to_lonlat(x: float, y: float) -> tuple[float, float]:
    """Dutch grid (RD, metres) -> lon, lat (Schreutelkamp and Strang van Hees; within a few metres of EPSG:28992)."""
    a, b = (x - 155000) * 1e-5, (y - 463000) * 1e-5
    lat = {(0, 1): 3235.65389, (2, 0): -32.58297, (0, 2): -.2475, (2, 1): -.84978, (0, 3): -.0655, (2, 2): -.01709,
           (1, 0): -.00738, (4, 0): .0053, (2, 3): -.00039, (4, 1): .00033, (1, 1): -.00012}
    lon = {(1, 0): 5260.52916, (1, 1): 105.94684, (1, 2): 2.45656, (3, 0): -.81885, (1, 3): .05594, (3, 1): -.05607,
           (0, 1): .01199, (3, 2): -.00256, (1, 4): .00128, (0, 2): .00022, (2, 0): -.00022, (5, 0): .00026}
    return (5.38720621 + sum(k * a**p * b**q for (p, q), k in lon.items()) / 3600,
            52.1551744 + sum(k * a**p * b**q for (p, q), k in lat.items()) / 3600)


def read_file(data: bytes, bbox) -> tuple[dt.datetime, dict, dict]:
    """KNMI netCDF file -> (time inside, {id: (lon, lat, z)}, {variable: {id: value}}), stations in the box only."""
    with netCDF4.Dataset("knmi.nc", memory=data) as d:
        v = d.variables
        t = netCDF4.num2date(float(np.ravel(v["time"][:])[0]), v["time"].units, only_use_cftime_datetimes=False,
                             only_use_python_datetimes=True)
        t = (t.replace(tzinfo=None) + dt.timedelta(microseconds=500000)).replace(microsecond=0)
        ids = [f"KNMI{str(s).strip().rsplit('-', 1)[-1]}" for s in np.ravel(v["wsi" if "wsi" in v else "station"][:])]
        if any(not re.fullmatch(r"KNMI\w{5}", s) for s in ids) or len(set(ids)) != len(ids):
            raise KnmiError(f"station ids not as expected: {[s for s in ids if ids.count(s) > 1 or len(s) != 9][:5]}")

        def column(name):
            return np.ma.filled(np.ma.ravel(v[name][:]).astype(float), np.nan)
        lon, lat, z = column("lon"), column("lat"), column("height")
        keep = [i for i in range(len(ids)) if bbox[0] <= lon[i] <= bbox[2] and bbox[1] <= lat[i] <= bbox[3]]
        pos = {ids[i]: (round(lon[i], 6), round(lat[i], 6), None if math.isnan(z[i]) else round(z[i], 2)) for i in keep}
        names = {n for ns in AT_HOUR.values() for n in ns} | {n for n, _ in SIX.values()} | set(HOURLY.values()) | {"TG"}
        values = {}
        for n in names & set(v):
            x = column(n)
            if len(x) != len(ids):
                raise KnmiError(f"{n}: {len(x)} values for {len(ids)} stations")
            values[n] = {ids[i]: float(x[i]) for i in keep if math.isfinite(x[i])}
        return t, pos, values


def read_gauges(data: bytes) -> tuple[dict, list]:
    """Gauge file -> ({end day: {number: (x km, y km, mm)}}, lines not understood)."""
    days, odd = defaultdict(dict), []
    for line in data.decode("latin-1").splitlines():
        m = GAUGE_LINE.fullmatch(line)
        if m and m[6] not in ("", "-") and int(m[6]) >= 0:
            days[dt.datetime.strptime(m[5], "%Y%m%d").date()][int(m[1])] = (int(m[3]), int(m[4]), int(m[6]) / 10)
        elif line.strip() and not m:
            odd.append(line)
    return days, odd


class Knmi:
    """http: downloads (no key); api_http: the API, key in its session header."""

    def __init__(self, cfg, http, dem=None, api_http=None):
        self.cfg, self.http, self.dem, self.api_http = cfg, http, dem, api_http
        self.api = cfg.get("knmi", "url", API).rstrip("/")
        self.bbox = tuple(cfg.get("knmi", "bbox", [2.0, 50.5, 7.6, 56.0]))
        self.patient = False             # by hand: wait for the next hour when the quota is used up
        self.sleep = time.sleep
        self.left = None                 # API requests left in this hour, as the last reply says
        self.done = {}                   # what was written, also when a step fails half-way

    # ------------------------------------------------------------- API
    def _api(self, path: str, params: dict | None = None):
        if self.api_http is None:
            from ..config import ConfigError
            raise ConfigError(f'KNMI API key missing: apikey = "..." in {self.cfg.get("knmi", "credentials")}')
        for attempt in range(8):
            try:
                r = self.api_http.get(f"{self.api}/{path}", params)
                break
            except HttpError as exc:     # a used-up quota is answered with HTTP 403, not 429 (seen 2 Jan 2027)
                if "Quota exceeded" not in str(exc):
                    raise
                if not self.patient or attempt == 7:
                    raise KnmiError(f"KNMI's quota of API requests per hour is used up ({path})") from exc
                log.info("knmi: hourly quota used up, trying again in 10 minutes")
                self.sleep(600)
        if r.status_code != 200:
            raise KnmiError(f"{path}: HTTP {r.status_code}")
        quota = {k.lower(): v for k, v in r.headers.items()}
        left = str(quota.get("x-ratelimit-remaining", ""))
        self.left = int(left) if left.isdigit() else None
        if self.patient and self.left is not None and self.left <= 2:
            wait = min(3600.0, max(5.0, float(quota.get("x-ratelimit-reset", 0)) - time.time() + 5))
            log.info("knmi: hourly quota used up, waiting %.0f s", wait)
            self.sleep(wait)
        return r.json()

    def files(self, kind: str, first: str, last: str) -> dict:
        """{file name: lastModified} with first <= date digits <= last (prefixes of the digits in the name)."""
        ds, version, prefix = SETS[kind]
        out, begin = {}, prefix + first
        while True:
            page = self._api(f"{ds}/versions/{version}/files",
                             {"maxKeys": PAGE, "orderBy": "filename", "sorting": "asc", "begin": begin}).get("files", [])
            names = [f["filename"] for f in page]
            new = [f for f in page if f["filename"].startswith(prefix) and f["filename"] not in out
                   and f["filename"][len(prefix):len(prefix) + len(last)] <= last]
            out.update({f["filename"]: f.get("lastModified", "") for f in new})
            if len(page) < PAGE or not new or names[-1] not in out:
                return out
            begin = names[-1]

    def fetch(self, kind: str, name: str) -> bytes:
        ds, version, _ = SETS[kind]
        if not re.fullmatch(r"[\w.\-]+", name):
            raise KnmiError(f"unexpected file name {name!r}")
        u = urlsplit(self._api(f"{ds}/versions/{version}/files/{name}/url")["temporaryDownloadUrl"])
        # the signature goes as parameters: feedcase/http.py does not log those
        r = self.http.get(f"{u.scheme}://{u.netloc}{u.path}", dict(parse_qsl(u.query, keep_blank_values=True)))
        if r.status_code != 200 or not r.content:
            raise KnmiError(f"{name}: HTTP {r.status_code}, {len(r.content)} bytes")
        return r.content

    # ------------------------------------------------------------- writing
    def _write(self, source: str, when: dt.datetime, pos: dict, values: dict) -> None:
        """{code: {id: value}} of one hour. Elements of which the source is not the main one: only stations the file lacks."""
        for code, st in values.items():
            if not st:
                continue
            path = hourly_path(self.cfg, "knmi", code, when)
            there = set()
            if code not in MAIN[source] and storage.exists(path):
                there = {r.sourceId for r in read_station_file(path)}
            rows = [Row.from_values(s, *pos[s], round_case(v, DECIMALS[code])) for s, v in sorted(st.items()) if s not in there]
            stats = update_station_file(path, rows) if rows else None
            self.done[str(path)] = (len(st), stats)

    @staticmethod
    def _clean(code: str, st: dict) -> dict:
        if code == "DD":                 # 990 = variable
            return {s: v for s, v in st.items() if 0 <= v <= 360}
        if code == "RR_1":
            return {s: max(v, 0.0) for s, v in st.items()}
        return st

    # ------------------------------------------------------------- 10-minute files
    def hourly(self, a: dt.datetime, b: dt.datetime) -> dict:
        """Hours a..b from the 10-minute files."""
        fmt = "%Y%m%d%H%M"
        names = self.files("10min", (a - 5 * TEN).strftime(fmt), b.strftime(fmt))
        by_hour = defaultdict(list)
        for n in names:
            t = name_time(n)
            by_hour[t.replace(minute=0) + (HOUR if t.minute else 0 * HOUR)].append(n)
        missing = []
        for h in sorted(by_hour):
            pos, series, at = {}, defaultdict(lambda: defaultdict(dict)), {}
            for n in sorted(by_hour[h]):
                t, p, v = read_file(self.fetch("10min", n), self.bbox)
                if not h - HOUR < t <= h:
                    raise KnmiError(f"{n}: time inside {t}, expected the hour that ends at {h}")
                pos.update(p)
                for code, (var, _) in SIX.items():
                    for s, x in v.get(var, {}).items():
                        series[code][s][t] = x
                if t == h:
                    at = v
            out = {}
            for code, options in AT_HOUR.items():
                st = {}
                for var in options:
                    for s, x in at.get(var, {}).items():
                        st.setdefault(s, x)
                out[code] = self._clean(code, st)
            for code, (_, fun) in SIX.items():
                out[code] = {s: fun(x.values()) for s, x in series[code].items() if len(x) == 6}
            if len(by_hour[h]) < 6:
                missing.append(f"{h:%d %HZ}")
            self._write("10min", h, pos, out)
        if missing:
            log.info("knmi: hours with fewer than six 10-minute files: %s", ", ".join(missing))
        return self.done

    # ------------------------------------------------------------- hourly, daily and gauge files
    def _hour_file(self, kind: str, name: str) -> None:
        t, pos, v = read_file(self.fetch(kind, name), self.bbox)
        if t != name_time(name) + HOUR:
            raise KnmiError(f"{name}: time inside {t}")
        self._write("hourly", t, pos, {c: self._clean(c, v.get(var, {})) for c, var in HOURLY.items()})

    def _day_file(self, kind: str, name: str) -> None:
        t, pos, v = read_file(self.fetch(kind, name), self.bbox)
        if t != name_time(name) + DAY:
            raise KnmiError(f"{name}: time inside {t}")
        rows = [Row.from_values(s, *pos[s], round_case(x, 1)) for s, x in sorted(v.get("TG", {}).items())]
        if rows:
            path = daily_path(self.cfg, "knmi", "TAM", (t - DAY).date())
            self.done[str(path)] = (len(rows), update_station_file(path, rows))

    def _gauge_file(self, kind: str, name: str) -> None:
        days, odd = read_gauges(self.fetch(kind, name))
        if odd:
            log.warning("knmi: %s: %d lines not understood, e.g. %r", name, len(odd), odd[0][:80])
        if not days:
            raise KnmiError(f"{name}: no gauge in the file")
        for day, st in sorted(days.items()):
            rows = []
            for no, (x, y, mm) in sorted(st.items()):
                lon, lat = (round(c, 4) for c in rd_to_lonlat(x * 1000, y * 1000))
                z = self.dem.elevation(lat, lon) if self.dem is not None else None
                rows.append(Row.from_values(f"KNMIN{no}", lon, lat, z, round_case(mm, 1)))
            path = daily_path(self.cfg, "knmi", "RR", day, GAUGE_WINDOW)
            self.done[str(path)] = (len(rows), update_station_file(path, rows))

    def _listed(self, what: str, first: dt.date, last: dt.date) -> list[tuple]:
        """[(time in the name, kind, file name, lastModified)]: a validated file hides the unvalidated one."""
        a, b = f"{first:%Y%m%d}", f"{last:%Y%m%d}"
        out = {}
        for kind in ((f"{what}-validated", what) if what != "gauges" else ("gauges",)):
            for n, mod in self.files(kind, a, b).items():
                out.setdefault(name_time(n), (kind, n, mod))
        return [(t, *x) for t, x in sorted(out.items())]

    def _one(self, kind: str, name: str) -> None:
        (self._hour_file if kind.startswith("hourly") else self._gauge_file if kind == "gauges" else self._day_file)(kind, name)

    def changed(self, today: dt.date) -> dict:
        """Night job: every hourly, daily and gauge file of the last `back_days` days (not before `files_since`) that is
        new or was replaced since it was read, newest first. Read files are noted in run/knmi_files.json after their
        values are written. Stops when fewer than `keep_requests` of the hourly quota are left: the rest waits for the next night."""
        first = max(today - dt.timedelta(days=int(self.cfg.get("knmi", "back_days", 40))),
                    dt.date.fromisoformat(self.cfg.get("knmi", "files_since", "2027-01-01")))
        keep = int(self.cfg.get("knmi", "keep_requests", 50))
        state_file = self.cfg.folder("run") / "knmi_files.json"
        try:
            state = json.loads(state_file.read_text())
        except (OSError, ValueError):
            state = {}
        listed = [x for what in ("gauges", "daily", "hourly") for x in reversed(self._listed(what, first, today))]
        todo = [x for x in listed if state.get(x[2]) != x[3]]
        state = {n: m for n, m in state.items() if name_time(n).date() >= first}
        try:
            for k, (_, kind, name, modified) in enumerate(todo):
                if self.left is not None and self.left < keep:
                    log.warning("knmi: %d files wait for the next run (%d requests left in this hour)", len(todo) - k, self.left)
                    break
                self._one(kind, name)
                state[name] = modified
        finally:
            state_file.parent.mkdir(parents=True, exist_ok=True)
            part = state_file.with_suffix(".part")
            part.write_text(json.dumps(state, indent=0, sort_keys=True))
            os.replace(part, state_file)
        return self.done

    def history(self, what: str, a, b, source: str = "both", say=print) -> dict:
        """By hand: every file of the period, whatever was read before. hourly: hours a..b, source 10min, hourly or both;
        daily: days a..b (TAM and the gauges). Waits when the hourly quota is used up."""
        self.patient = True
        total = {}
        step = a
        while step <= b:
            self.done = {}
            if what == "hourly":
                end = min(b, step.replace(hour=23))
                if source != "hourly":
                    self.hourly(step, end)
                if source != "10min":
                    for t, kind, name, _ in self._listed("hourly", (step - HOUR).date(), (end - HOUR).date()):
                        if step <= t + HOUR <= end:
                            self._one(kind, name)
                nxt = end + HOUR
            else:
                end = min(b, step + 30 * DAY)
                for w in ("daily", "gauges"):
                    for _, kind, name, _ in self._listed(w, step, end):
                        self._one(kind, name)
                nxt = end + DAY
            say(f"{step:%Y-%m-%d}: {len(self.done)} files, {sum(n for n, _ in self.done.values())} station lines")
            total.update(self.done)
            step = nxt
        return total


def make_knmi(cfg, http, dem=None) -> Knmi:
    """With the API key from [knmi] credentials (apikey = "..."), if the file exists."""
    from ..http import Http
    api_http = None
    cred = cfg.get("knmi", "credentials")
    path = Path(cred).expanduser() if cred else None
    if path is not None and path.exists():
        m = re.search(r'^\s*apikey\s*=\s*"?([^"\s]+)"?\s*$', path.read_text(encoding="utf-8"), re.M)
        if m:
            api_http = Http.from_config(cfg)
            api_http.session.headers["Authorization"] = m.group(1)
            api_http.session.max_redirects = 0         # the key must not follow a redirect to another host
    return Knmi(cfg, http, dem, api_http)
