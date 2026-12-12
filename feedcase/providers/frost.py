"""Frost v1 (frost-rc.met.no/api/v1), as CASE v2's Frost files (gibson + Frost v0).

Requests (whole area: polygon, levels=all, sensors=all, qualitycodes=all, explicit
elementids, never itemlimit):
- hourly H: instant elements at H:00 (TA, UU, PR, FF, DD, FG, DG, RR_1 PT1H), the
  hourly extremes at H:00 (TAX_1, TAN_1), 10-minute precipitation H-0:50..H:00;
- daily D: RR (P1D stamped D 06:00), TAM (P1D stamped D 23:00), 12-hour min/max
  stamped D 06:00 and D 18:00 (TAN_D/TAX_D = min/max of the two).
Every request goes to `obs/ranked/get` and `obs/base/get`: a station's ranked series
wins; stations that ranked drops are filled from base (typeid order in the config).
Kept: sensor 0, the element's standard level (else level not set), quality codes in
the config (CASE v2: 0, 1, 2, 5, 6, missing).
Values are rounded half up to the CASE v2 decimals of the element (after removing
32-bit float noise); precipitation -1 (no precipitation) is written as 0.
RR_010 = sum of the six 10-minute values HH-0:50..HH:00, each first rounded to
0.1 mm, at least 5 values (gibson rule); RR_1 = the PT1H value, else RR_010's sum.
TA_010 = TA from series at 1- or 10-minute resolution (ranked, base PT1M/PT10M).
Station id METSN<stationid>:0; lon/lat/z from the station location valid at the
observation time.
Daily fallbacks from CASE v3 hourly files: TAX/TAN = max/min of TAX_1/TAN_1 over
D-1 19..D 18; TAM = mean of TA D 01..D+1 00 (00to00); TAMRR = mean of TA D-1 07..D 06.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from ..config import DailyProduct
from ..names import daily_path, hourly_path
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
PRECIP = ("RR_1", "RR_010", "RR")
FINE = ("PT1M", "PT10M")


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
        self.missing_location: set[int] = set()

    # ------------------------------------------------------------- requests
    def fetch(self, time: str, elements: list[Element]) -> list[Obs]:
        els = {e.elementid: e for e in elements}
        out = []
        for ep in self.endpoints:
            params = {"incobs": "true", "polygon": self.polygon, "time": time,
                      "elementids": ",".join(els), "levels": "all", "sensors": "all",
                      "qualitycodes": "all"}
            resp = self.http.get(f"{self.url}/obs/{ep}/get", params=params)
            if resp.status_code == 404:
                continue
            try:
                reply = resp.json()
            except ValueError as exc:
                raise FrostError(f"Frost v1 {ep} {time}: reply is not JSON") from exc
            out += parse_reply(reply, ep == "ranked", self.qok, els)
        return out

    def _prio(self, o: Obs) -> tuple:
        """ranked first, then base by typeid order (sign ignored), standard level first."""
        t = abs(o.typeid) if o.typeid is not None else 10**9
        rank = self.typeids.index(t) if t in self.typeids else len(self.typeids) + t
        return (not o.ranked, o.level is None, rank)

    def best(self, obs: list[Obs], time: str | None = None, fine_only: bool = False) -> dict:
        """{(element, station, time): Obs} — one observation per station and time."""
        out = {}
        for o in obs:
            if time and o.time != time:
                continue
            if fine_only and not o.ranked and o.resolution not in FINE:
                continue
            k = (o.element, o.station, o.time)
            if k not in out or self._prio(o) < self._prio(out[k]):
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
        return summary

    # ------------------------------------------------------------- hourly
    def hourly_rows(self, hour: dt.datetime) -> dict:
        t = ts(hour)
        rows = defaultdict(list)
        inst = self.fetch(t, INSTANT + EXTREMES)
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
        p10 = self.fetch(f"{ts(hour - dt.timedelta(minutes=50))}/{ts(hour + dt.timedelta(minutes=10))}", [PT10M])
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
        summary = {}
        h = start
        while h <= end:
            summary.update(self._write(self.hourly_rows(h), "hourly"))
            h += dt.timedelta(hours=1)
        return summary

    # ------------------------------------------------------------- daily
    def daily_rows(self, day: dt.date) -> dict:
        d0 = dt.datetime.combine(day, dt.time())
        span = f"{ts(d0)}/{ts(d0 + dt.timedelta(days=1))}"
        rows = defaultdict(list)
        obs = self.fetch(span, [RR_D, TAM_D, TAX_12, TAN_12])
        best = self.best(obs)
        t06, t18, t23 = (ts(d0 + dt.timedelta(hours=h)) for h in (6, 18, 23))
        ext = defaultdict(dict)
        for (el, st, tt), o in best.items():
            if el == RR_D.elementid and tt == t06:
                rows[("RR", day)].append(self._row(o, o.value, RR_D))
            elif el == TAM_D.elementid and tt == t23:
                rows[("TAM", day)].append(self._row(o, o.value, TAM_D))
            elif el in (TAX_12.elementid, TAN_12.elementid) and tt in (t06, t18):
                ext[(el, st)][tt] = o
        for (el, st), d in ext.items():
            if len(d) == 2:
                e = TAX_12 if el == TAX_12.elementid else TAN_12
                f = max if e is TAX_12 else min
                o = d[t18]
                rows[(e.code, day)].append(self._row(o, f(x.value for x in d.values()), e))
        # fallbacks from CASE v3 hourly files
        from ..aggregate import daily_rows as agg_rows
        fallbacks = [("TAX", DailyProduct("frost", "TAX_1", "max", 18, "TAX")),
                     ("TAN", DailyProduct("frost", "TAN_1", "min", 18, "TAN")),
                     ("TAM", DailyProduct("frost", "TA", "mean", 0, "TAM")),
                     ("TAMRR", DailyProduct("frost", "TA", "mean", 6, "TAMRR"))]
        for code, prod in fallbacks:
            have = {r.sourceId for r in rows.get((code, day), []) if r is not None}
            for r in agg_rows(self.cfg, prod, day):
                if r.sourceId not in have and r.value != "NA":
                    # same decimals as the Frost daily values (CASE v2 format)
                    rows[(code, day)].append(Row(r.sourceId, r.lon, r.lat, r.z,
                                                 format_number(round_case(float(r.value), 1))))
        return rows

    def daily(self, first: dt.date, last: dt.date) -> dict:
        summary = {}
        d = first
        while d <= last:
            summary.update(self._write(self.daily_rows(d), "daily"))
            d += dt.timedelta(days=1)
        return summary
