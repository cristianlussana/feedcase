"""Frost v1 (frost-rc.met.no/api/v1), as CASE v2's Frost files (gibson + Frost v0).

Requests (whole area: polygon, levels=all, sensors=all, qualitycodes=all, explicit
elementids, never itemlimit):
- hourly H: instant elements at H:00 (TA, UU, PR, FF, DD, FG, DG, RR_1 PT1H), the
  hourly extremes at H:00 (TAX_1, TAN_1), 10-minute precipitation H-0:50..H:00;
- daily D: RR (P1D stamped D 06:00), TAM (P1D stamped D 23:00), 12-hour min/max
  stamped D 06:00 and D 18:00 (TAN_D/TAX_D = min/max of the two), 10-minute
  extremes D-1 18:00..D 18:10.
Every request goes to `obs/ranked/get` and `obs/base/get`. Series choice, closest to
CASE v2 (Frost v0) in the checks of 1 and 12 Dec 2026: hourly values ([frost]
prefer_hourly = "base") base series in the typeid order of the config, ranked only for
stations base lacks (ranked picks e.g. SN85890 PR typeid 342, CASE v2 has 501); daily
values (prefer_daily = "ranked") ranked first, then base by typeid (base-first changes
3 RR values of 1 Dec, e.g. SN26580 typeid -504 instead of -4). Per element exceptions
for hourly values ([frost] prefer_hourly_elements, CASE codes): RR_1 and RR_010 ranked
first (13/14 Dec 2026: ranked equal to or better than base for precipitation, e.g.
SN26975 typeid -4 vs -504; base better for TA, TA_010, PR).
Kept: sensor 0, the element's standard level (else level not set), quality codes in
the config (CASE v2: 0, 1, 2, 5, 6, missing).
Values are rounded half up to the CASE v2 decimals of the element (after removing
32-bit float noise); precipitation -1 (no precipitation) is written as 0.
RR_010 = sum of the six 10-minute values HH-0:50..HH:00, each first rounded to
0.1 mm, at least 5 values (gibson rule); RR_1 = the PT1H value, else RR_010's sum.
TA_010 = TA from series at 1- or 10-minute resolution (ranked, base PT1M/PT10M).
Station id METSN<stationid>:0; lon/lat/z from the station location valid at the
observation time.
Daily values only from sources that reproduce CASE v2 (Frost v0): RR, TAM from the
P1D values; TAX/TAN from the 12-hour values, else from the 10-minute extremes over
D-1 18:00 < t <= D 18:00 (road weather stations); TAMRR = mean of the CASE v3 hourly
TA D-1 07..D 06 (Frost v1 has no TAMRR; equal to CASE v2 at 500 of 506 stations).
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import time
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from ..config import DailyProduct
from ..names import daily_path, hourly_path
from ..http import DeadlineError, HttpError
from ..stationfile import Row, format_number, update_station_file

log = logging.getLogger("feedcase.frost")

@dataclass(frozen=True)
class Element:
    code: str
    elementid: str
    level: int | None
    decimals: int


INSTANT = [
    Element("TA", "air_temperature", 200, 1),
    Element("UU", "relative_humidity", 200, 0),
    Element("PR", "air_pressure_at_sea_level", None, 1),
    Element("FF", "wind_speed", 1000, 1),
    Element("DD", "wind_from_direction", 1000, 0),
    Element("FG", "wind_speed_of_gust", 1000, 1),
    Element("DG", "wind_from_direction_of_gust", 1000, 0),
    Element("RR_1", "sum(precipitation_amount PT1H)", 200, 1),
]
EXTREMES = [Element("TAX_1", "max(air_temperature PT1H)", 200, 1),
            Element("TAN_1", "min(air_temperature PT1H)", 200, 1)]
PT10M = Element("RR_010", "sum(precipitation_amount PT10M)", 200, 1)
RR_D = Element("RR", "sum(precipitation_amount P1D)", 200, 1)
TAM_D = Element("TAM", "mean(air_temperature P1D)", 200, 1)
TAX_12 = Element("TAX", "max(air_temperature PT12H)", 200, 1)
TAN_12 = Element("TAN", "min(air_temperature PT12H)", 200, 1)
TAX_10 = Element("TAX", "max(air_temperature PT10M)", 200, 1)
TAN_10 = Element("TAN", "min(air_temperature PT10M)", 200, 1)
MIN_10M = 130            # 10-minute extremes needed for TAX/TAN (90 % of 144, CASE rule)
PRECIP = ("RR_1", "RR_010", "RR")
FINE = ("PT1M", "PT10M")
# files every hour has (FG and DG have few or no stations)
HOUR_FILES = ("TA", "TA_010", "UU", "PR", "FF", "DD", "RR_1", "RR_010", "TAX_1", "TAN_1")


class FrostError(RuntimeError):
    pass


def read_credentials(path: str | Path) -> tuple[str, str]:
    """curl config with `user = "<client id>:<secret>"` (secret may be empty)."""
    text = Path(path).expanduser().read_text()
    m = re.search(r'^\s*user\s*=?\s*"?([^":\s]+):([^"\s]*)"?\s*$', text, re.M)
    if not m:
        raise FrostError(f"{path}: no line user = \"<client id>:<secret>\"")
    return m.group(1), m.group(2)


def round_case(value: float, decimals: int) -> float:
    """Half-up rounding to `decimals` after removing 32-bit float noise (9.649999618 -> 9.65 -> 9.7)."""
    d = Decimal(f"{float(value):.7g}")
    return float(d.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP))


def ts(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _hours(a: dt.datetime, b: dt.datetime) -> list[dt.datetime]:
    return [a + dt.timedelta(hours=k) for k in range(int((b - a).total_seconds() // 3600) + 1)]


@dataclass
class Obs:
    station: int
    element: str
    level: int | None
    typeid: int | None
    resolution: str | None
    time: str
    value: float
    location: tuple[float, float, float | None] | None
    ranked: bool


def location_at(header: dict, time: str):
    for loc in header.get("extra", {}).get("station", {}).get("location", []) or []:
        if loc.get("from", "") <= time < loc.get("to", "9999"):
            v = loc.get("value", {})
            try:
                lon, lat = float(v["longitude"]), float(v["latitude"])
            except (KeyError, TypeError, ValueError):
                return None
            z = v.get("elevation(masl/hs)")
            try:
                z = float(z) if z not in (None, "") else None
            except ValueError:
                z = None
            return lon, lat, z
    return None


def parse_reply(reply: dict, ranked: bool, qok: set, elements: dict[str, Element]) -> list[Obs]:
    """Observations of sensor 0 at the element's standard level (or no level), good quality."""
    out = []
    for s in (reply or {}).get("data", {}).get("tseries", []) or []:
        h = s.get("header", {})
        hid = h.get("id", {})
        el = h.get("extra", {}).get("element", {}).get("id")
        e = elements.get(el)
        if e is None or hid.get("sensor") != 0:
            continue
        level = hid.get("level")
        if level not in (e.level, None):
            continue
        res = h.get("extra", {}).get("timeseries", {}).get("timeresolution")
        for o in s.get("observations", []) or []:
            b = o.get("body", {})
            v = b.get("value")
            if v is None or b.get("qualitycode") not in qok:
                continue
            try:
                v = float(v)
            except (TypeError, ValueError):
                continue
            t = o.get("time", "")
            out.append(Obs(hid.get("stationid"), el, level, hid.get("typeid"), res, t, v,
                           location_at(h, t), ranked))
    return out


class Frost:
    def __init__(self, cfg, http):
        self.cfg = cfg
        self.http = http
        self.url = cfg.get("frost", "url", "https://frost-rc.met.no/api/v1").rstrip("/")
        self.polygon = cfg.get("frost", "polygon")
        q = cfg.get("frost", "qualitycodes", [0, 1, 2, 5, 6, -1])
        self.qok = {None if x == -1 else int(x) for x in q}
        self.typeids = [int(x) for x in cfg.get("frost", "base_typeids", [])]
        self.endpoints = cfg.get("frost", "endpoints", ["ranked", "base"])
        self.prefer_hourly = cfg.get("frost", "prefer_hourly", "base")
        self.prefer_daily = cfg.get("frost", "prefer_daily", "ranked")
        for key, val in (("prefer_hourly", self.prefer_hourly), ("prefer_daily", self.prefer_daily)):
            if val not in ("base", "ranked"):
                raise FrostError(f"[frost] {key} must be 'base' or 'ranked', not {val!r}")
        # hourly exceptions per CASE code -> per Frost elementid
        by_code = {e.code: e.elementid for e in INSTANT + EXTREMES}
        by_code["RR_010"] = PT10M.elementid
        self.prefer_element: dict[str, str] = {}
        for code, val in (cfg.get("frost", "prefer_hourly_elements", {}) or {}).items():
            if code not in by_code:
                raise FrostError(f"[frost] prefer_hourly_elements: {code!r} is not one of "
                                 + ", ".join(sorted(by_code)) + " (TA_010 follows TA)")
            if val not in ("base", "ranked"):
                raise FrostError(f"[frost] prefer_hourly_elements {code}: 'base' or 'ranked', not {val!r}")
            self.prefer_element[by_code[code]] = val
        self.instant_max_hours = int(cfg.get("frost", "instant_max_hours", 6))
        self.chunk_hours = int(cfg.get("frost", "chunk_hours", 24))
        self.missing_location: set[int] = set()
        self.failed_elements: set[str] = set()    # elements skipped after a split (see _fetch_split)
        # at most this many elements per request (0 = all in one); halved for the rest of the run
        # whenever a request fails (Frost 503 for the all-element request from 1 Jan 2027)
        self.max_elements = int(cfg.get("frost", "max_elements_per_request", 0))
        # today (UTC) only as single times, never as a long interval (Frost v1 hangs on them from
        # 2 Jan 2027: HTTP 504 after 5 min); see `daily_rows` and `hourly`
        self.today_single = bool(cfg.get("frost", "today_single_times", False))
        self.today_max_hours = int(cfg.get("frost", "today_max_hours", 4))
        self.clock = lambda: dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        self.done: dict = {}                      # files written so far (kept when a later request fails)

    # ------------------------------------------------------------- requests
    def fetch(self, time: str, elements: list[Element]) -> list[Obs]:
        out = []
        for ep in self.endpoints:
            todo = list(elements)
            while todo:
                n = self.max_elements or len(todo)
                out += self._fetch_split(ep, time, todo[:n])
                todo = todo[n:]
        return out

    def _fetch_split(self, ep: str, time: str, elements: list[Element]) -> list[Obs]:
        """One request for all elements; if Frost still fails after the retries (e.g. HTTP 503
        "upstream connect error", seen from 1 Jan 2027 02 UTC for the whole-area request with all
        hourly elements), the element list is split in halves and tried again, down to single
        elements. An element that fails alone is skipped (logged), so the others are still written."""
        els = {e.elementid: e for e in elements}
        params = {"incobs": "true", "polygon": self.polygon, "time": time,
                  "elementids": ",".join(els), "levels": "all", "sensors": "all",
                  "qualitycodes": "all"}
        try:
            resp = self.http.get(f"{self.url}/obs/{ep}/get", params=params)
        except DeadlineError:
            raise
        except HttpError as exc:
            if len(elements) == 1:
                log.warning("Frost v1 %s %s %s: skipped, %s", ep, time, elements[0].elementid, exc)
                self.failed_elements.add(elements[0].elementid)
                return []
            half = len(elements) // 2
            self.max_elements = half if not self.max_elements else min(self.max_elements, half)
            log.warning("Frost v1 %s %s: %d elements failed (%s); split in %d + %d", ep, time,
                        len(elements), str(exc)[:120], half, len(elements) - half)
            return (self._fetch_split(ep, time, elements[:half])
                    + self._fetch_split(ep, time, elements[half:]))
        if resp.status_code == 404:
            return []
        try:
            reply = resp.json()
        except ValueError as exc:
            raise FrostError(f"Frost v1 {ep} {time}: reply is not JSON") from exc
        return parse_reply(reply, ep == "ranked", self.qok, els)

    def _prio(self, o: Obs, prefer: str) -> tuple:
        """Series order: standard level first; then, with prefer = "base", base series by
        typeid order (sign ignored) and ranked only for stations base lacks; with
        prefer = "ranked", ranked first, then base by typeid order."""
        t = abs(o.typeid) if o.typeid is not None else 10**9
        rank = self.typeids.index(t) if t in self.typeids else len(self.typeids) + t
        endpoint = o.ranked if prefer == "base" else not o.ranked
        return (o.level is None, endpoint, rank)

    def best(self, obs: list[Obs], time: str | None = None, fine_only: bool = False,
             prefer: str | None = None) -> dict:
        """{(element, station, time): Obs} — one observation per station and time."""
        out = {}
        for o in obs:
            if time and o.time != time:
                continue
            if fine_only and not o.ranked and o.resolution not in FINE:
                continue
            k = (o.element, o.station, o.time)
            p = prefer or self.prefer_element.get(o.element) or self.prefer_hourly
            if k not in out or self._prio(o, p) < self._prio(out[k], p):
                out[k] = o
        return out

    def _row(self, o: Obs, value: float, e: Element) -> Row | None:
        if o.location is None:
            self.missing_location.add(o.station)
            return None
        v = round_case(value, e.decimals)
        if e.code in PRECIP and v == -1:
            v = 0.0
        lon, lat, z = o.location
        return Row.from_values(f"METSN{o.station}:0", lon, lat, z, v)

    def _write(self, rows: dict, kind: str) -> dict:
        summary = {}
        for (code, when), rr in sorted(rows.items(), key=lambda x: (x[0][0], x[0][1])):
            rr = [r for r in rr if r is not None]
            if not rr:
                continue
            path = (hourly_path(self.cfg, "frost", code, when) if kind == "hourly"
                    else daily_path(self.cfg, "frost", code, when))
            summary[str(path)] = (len(rr), update_station_file(path, rr))
        self.done.update(summary)
        return summary

    # ------------------------------------------------------------- hourly
    def hourly_rows(self, hour: dt.datetime, inst: list[Obs] | None = None,
                    p10: list[Obs] | None = None) -> dict:
        """Rows of hour H. `inst`/`p10`: observations already fetched for a longer span
        (catch-up); otherwise one instant request and one 10-minute request."""
        t = ts(hour)
        rows = defaultdict(list)
        if inst is None:
            inst = self.fetch(t, INSTANT + EXTREMES)
        if p10 is None:
            p10 = self.fetch(f"{ts(hour - dt.timedelta(minutes=50))}/{ts(hour + dt.timedelta(minutes=10))}", [PT10M])
        best = self.best(inst, t)
        by_el = {e.elementid: e for e in INSTANT + EXTREMES}
        for (el, st, _), o in best.items():
            e = by_el[el]
            rows[(e.code, hour)].append(self._row(o, o.value, e))
        # TA_010: TA from 1- or 10-minute series
        ta = Element("TA_010", "air_temperature", 200, 1)
        for (el, st, _), o in self.best(inst, t, fine_only=True).items():
            if el == "air_temperature":
                rows[("TA_010", hour)].append(self._row(o, o.value, ta))
        # 10-minute precipitation: RR_010, and RR_1 where no PT1H value
        steps = {ts(hour - dt.timedelta(minutes=10 * k)) for k in range(6)}
        per = defaultdict(dict)
        for (el, st, tt), o in self.best(p10).items():
            if tt in steps and (o.ranked or o.resolution in (None, "PT10M")):
                per[st][tt] = o
        have_rr1 = {st for (el, st, _), o in best.items() if el == "sum(precipitation_amount PT1H)"}
        rr1 = next(e for e in INSTANT if e.code == "RR_1")
        for st, vals in per.items():
            if len(vals) < 5:
                continue
            total = sum(round_case(o.value, 1) for o in vals.values())
            o = vals[max(vals)]
            rows[("RR_010", hour)].append(self._row(o, total, PT10M))
            if st not in have_rr1:
                rows[("RR_1", hour)].append(self._row(o, total, rr1))
        return rows

    def hourly(self, start: dt.datetime, end: dt.datetime) -> dict:
        """Hours start..end. Up to `instant_max_hours` hours: one instant request per
        hour (ranked + base); longer spans (catch-up): one request per `chunk_hours`
        hours, the values at HH:00 taken from the 1-minute series. With `today_single_times`
        these intervals stop at midnight; of today only hours that lack a file are asked, one
        by one, the oldest first, at most `today_max_hours` (the hourly runs did the others)."""
        summary = {}
        nh = int((end - start).total_seconds() // 3600) + 1
        if nh <= self.instant_max_hours:
            h = start
            while h <= end:
                t0 = time.monotonic()
                summary.update(self._write(self.hourly_rows(h), "hourly"))
                log.info("frost hourly %s done (%.0f s)", h.strftime("%Y-%m-%dT%H"), time.monotonic() - t0)
                h += dt.timedelta(hours=1)
            return summary
        today = dt.datetime.combine(self.clock().date(), dt.time())
        if self.today_single and end >= today:
            todo = [h for h in _hours(max(start, today), end) if self._lacks_file(h)]
            if len(todo) > self.today_max_hours:
                log.warning("frost hourly: %d hours of today lack a file, only the first %d are asked now",
                            len(todo), self.today_max_hours)
            end_past = today - dt.timedelta(hours=1)
        else:
            todo, end_past = [], end
        c0, end = start, end_past
        while c0 <= end:
            c1 = min(end, c0 + dt.timedelta(hours=self.chunk_hours - 1))
            t0 = time.monotonic()
            inst = self.fetch(f"{ts(c0)}/{ts(c1 + dt.timedelta(minutes=1))}", INSTANT + EXTREMES)
            p10 = self.fetch(f"{ts(c0 - dt.timedelta(minutes=50))}/{ts(c1 + dt.timedelta(minutes=10))}", [PT10M])
            h = c0
            while h <= c1:
                summary.update(self._write(self.hourly_rows(h, inst, p10), "hourly"))
                h += dt.timedelta(hours=1)
            log.info("frost hourly %s .. %s done (%.0f s)", c0.strftime("%Y-%m-%dT%H"),
                     c1.strftime("%Y-%m-%dT%H"), time.monotonic() - t0)
            del inst, p10
            c0 = c1 + dt.timedelta(hours=1)
        for h in todo[:self.today_max_hours]:
            t0 = time.monotonic()
            summary.update(self._write(self.hourly_rows(h), "hourly"))
            log.info("frost hourly %s (today, file missing) done (%.0f s)", h.strftime("%Y-%m-%dT%H"),
                     time.monotonic() - t0)
        return summary

    def _lacks_file(self, hour: dt.datetime) -> bool:
        return any(not hourly_path(self.cfg, "frost", c, hour).exists() for c in HOUR_FILES)

    # ------------------------------------------------------------- daily
    def daily_rows(self, day: dt.date) -> dict:
        """Daily values of day D. Only sources that reproduce the CASE v2 values:
        RR (P1D @ D 06), TAM (P1D @ D 23), TAX/TAN from the 12-hour values @ D 06 and
        D 18, else from the 10-minute extremes over D-1 18:00 < t <= D 18:00 (>= 130 of
        144, the road weather stations), TAMRR = mean of the CASE v3 hourly TA
        D-1 07..D 06 (CASE v2 aggregation rules)."""
        d0 = dt.datetime.combine(day, dt.time())
        span = f"{ts(d0)}/{ts(d0 + dt.timedelta(days=1))}"
        rows = defaultdict(list)
        now = self.clock()
        single = self.today_single and day >= now.date()
        if single:
            # today: only the stamps that exist already, each as a single time; the 12-hour extremes
            # need both 06 and 18 UTC. TAM and the 10-minute extremes come when the day is over
            obs = []
            if now >= d0 + dt.timedelta(hours=18):
                obs += self.fetch(ts(d0 + dt.timedelta(hours=6)), [RR_D, TAX_12, TAN_12])
                obs += self.fetch(ts(d0 + dt.timedelta(hours=18)), [TAX_12, TAN_12])
            elif now >= d0 + dt.timedelta(hours=6):
                obs += self.fetch(ts(d0 + dt.timedelta(hours=6)), [RR_D])
        else:
            obs = self.fetch(span, [RR_D, TAM_D, TAX_12, TAN_12])
        best = self.best(obs, prefer=self.prefer_daily)
        t06, t18, t23 = (ts(d0 + dt.timedelta(hours=h)) for h in (6, 18, 23))
        ext = defaultdict(dict)
        for (el, st, tt), o in best.items():
            if el == RR_D.elementid and tt == t06:
                rows[("RR", day)].append(self._row(o, o.value, RR_D))
            elif el == TAM_D.elementid and tt == t23:
                rows[("TAM", day)].append(self._row(o, o.value, TAM_D))
            elif el in (TAX_12.elementid, TAN_12.elementid) and tt in (t06, t18):
                ext[(el, st)][tt] = o
        have = {"TAX": set(), "TAN": set()}
        for (el, st), d in ext.items():
            if len(d) == 2:
                e = TAX_12 if el == TAX_12.elementid else TAN_12
                f = max if e is TAX_12 else min
                rows[(e.code, day)].append(self._row(d[t18], f(x.value for x in d.values()), e))
                have[e.code].add(st)
        # 10-minute extremes over (D-1 18:00, D 18:00]
        a10, b10 = d0 - dt.timedelta(hours=6), d0 + dt.timedelta(hours=18)
        obs10 = [] if single else self.fetch(f"{ts(a10)}/{ts(b10 + dt.timedelta(minutes=10))}", [TAX_10, TAN_10])
        lo, hi = ts(a10), ts(b10)
        per = defaultdict(dict)
        for (el, st, tt), o in self.best(obs10, prefer=self.prefer_daily).items():
            if lo < tt <= hi:
                per[(el, st)][tt] = o
        for (el, st), d in per.items():
            e = TAX_10 if el == TAX_10.elementid else TAN_10
            if st in have[e.code] or len(d) < MIN_10M:
                continue
            f = max if e is TAX_10 else min
            rows[(e.code, day)].append(self._row(d[max(d)], f(x.value for x in d.values()), e))
        # TAMRR from the CASE v3 hourly files (Frost v1 has no TAMRR)
        from ..aggregate import daily_rows as agg_rows
        for r in agg_rows(self.cfg, DailyProduct("frost", "TA", "mean", 6, "TAMRR"), day):
            if r.value != "NA":
                rows[("TAMRR", day)].append(Row(r.sourceId, r.lon, r.lat, r.z,
                                                format_number(round_case(float(r.value), 1))))
        return rows

    def daily(self, first: dt.date, last: dt.date) -> dict:
        summary = {}
        d = first
        while d <= last:
            t0 = time.monotonic()
            summary.update(self._write(self.daily_rows(d), "daily"))
            log.info("frost daily %s done (%.0f s)", d.isoformat(), time.monotonic() - t0)
            d += dt.timedelta(days=1)
        return summary
