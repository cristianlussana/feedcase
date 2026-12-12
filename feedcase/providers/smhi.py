"""SMHI open data (metobs), as CASE v2 (case_realtime_smhi_opendata[_dev].R + gibson).

Hourly parameters: TA 1, DD 3, FF 4, UU 6, RR_1 7, PR 9, FG 21.
- latest-hour: parameter/{p}/station-set/all/period/latest-hour (one request per
  parameter, every station; CASE v2 production script);
- latest-day / latest-months: parameter/{p}.json (active stations) then
  parameter/{p}/station/{key}/period/<period>/data.json for each station (CASE v2 dev
  script, --latest_day / --latest_months).
Official daily values (new in CASE v3): TAM 2, RR 5, TAN 19, TAX 20, per station.
Each daily value has from/to (epoch ms) and ref; CASE labels it with the date of
(to - 1 s): parameter 2 (D 00 -> D+1 00) -> TAM_D; 5 (D 06 -> D+1 06, ref D) ->
RR_{D+1}; 19/20 (D-1 18 -> D 18) -> TAN_D/TAX_D.
Quality kept: G, Y and missing (R dropped). Station id SMHI<key>; lon/lat/z from the
station listing (`height` there is the station elevation; in per-station data.json it
is the sensor height above ground and is not used).
"""

from __future__ import annotations

import datetime as dt
import logging
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from ..names import daily_path, hourly_path
from ..stationfile import Row, update_station_file

log = logging.getLogger("feedcase.smhi")

HOURLY = {"TA": 1, "DD": 3, "FF": 4, "UU": 6, "RR_1": 7, "PR": 9, "FG": 21}
DAILY = {"TAM": 2, "RR": 5, "TAN": 19, "TAX": 20}


@dataclass(frozen=True)
class Station:
    key: str
    lat: float | None
    lon: float | None
    height: float | None


def _f(x):
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def ms_to_utc(ms) -> dt.datetime:
    return dt.datetime.fromtimestamp(int(ms) / 1000, dt.timezone.utc).replace(tzinfo=None)


def daily_label(to_ms) -> dt.date:
    """CASE label of an SMHI daily value: date of (to - 1 s), UTC."""
    return (ms_to_utc(to_ms) - dt.timedelta(seconds=1)).date()


def station_from_json(s: dict) -> Station:
    return Station(str(s.get("key")), _f(s.get("latitude")), _f(s.get("longitude")),
                   _f(s.get("height")))


class Smhi:
    def __init__(self, cfg, http):
        self.cfg = cfg
        self.http = http
        self.url = cfg.get("smhi", "url", "https://opendata-download-metobs.smhi.se/api/version/1.0")
        self.parallel = int(cfg.get("smhi", "parallel", 4))
        self.quality_ok = set(cfg.get("smhi", "quality_ok", ["G", "Y", ""]))

    def _ok(self, v: dict) -> float | None:
        q = v.get("quality") or ""
        if q not in self.quality_ok:
            return None
        return _f(v.get("value"))

    def _json(self, path: str):
        resp = self.http.get(f"{self.url}/{path}")
        if resp.status_code == 404:
            return None
        return resp.json()

    def _row(self, st: Station, value: float) -> Row:
        return Row.from_values(f"SMHI{st.key}", st.lon, st.lat, st.height, value)

    @staticmethod
    def _write(rows: dict, kind: str, cfg) -> dict:
        summary = {}
        for (code, when), rr in sorted(rows.items()):
            rr = list({r.sourceId: r for r in rr}.values())      # one line per station
            path = (hourly_path(cfg, "smhi", code, when) if kind == "hourly"
                    else daily_path(cfg, "smhi", code, when))
            summary[str(path)] = (len(rr), update_station_file(path, rr))
        return summary

    # ------------------------------------------------------------- hourly
    def latest_hour(self, codes=tuple(HOURLY)) -> dict:
        rows = defaultdict(list)
        for c in codes:
            d = self._json(f"parameter/{HOURLY[c]}/station-set/all/period/latest-hour/data.json")
            for s in (d or {}).get("station", []) or []:
                st = station_from_json(s)
                for v in s.get("value") or []:
                    x = self._ok(v)
                    if x is None or v.get("date") is None:
                        continue
                    t = ms_to_utc(v["date"])
                    if t.minute or t.second:
                        continue
                    rows[(c, t)].append(self._row(st, x))
        return self._write(rows, "hourly", self.cfg)

    def stations(self, param: int) -> list[Station]:
        """Active stations of a parameter (parameter/{p}.json)."""
        d = self._json(f"parameter/{param}.json") or {}
        return [station_from_json(s) for s in d.get("station", []) if s.get("active")]

    def _per_station(self, param: int, period: str, stations: list[Station]):
        def one(st):
            try:
                d = self._json(f"parameter/{param}/station/{st.key}/period/{period}/data.json")
            except Exception as exc:                   # one station must not stop the rest
                log.warning("SMHI %s station %s: %s", param, st.key, exc)
                return st, []
            return st, (d or {}).get("value") or []
        with ThreadPoolExecutor(max_workers=self.parallel) as ex:
            yield from ex.map(one, stations)

    def hourly_period(self, period: str = "latest-day", codes=tuple(HOURLY),
                      start: dt.datetime | None = None, end: dt.datetime | None = None) -> dict:
        """latest-day or latest-months for every active station; optionally only the hours
        start..end are written."""
        rows = defaultdict(list)
        for c in codes:
            for st, values in self._per_station(HOURLY[c], period, self.stations(HOURLY[c])):
                for v in values:
                    x = self._ok(v)
                    if x is None or v.get("date") is None:
                        continue
                    t = ms_to_utc(v["date"])
                    if t.minute or t.second or (start and t < start) or (end and t > end):
                        continue
                    rows[(c, t)].append(self._row(st, x))
        return self._write(rows, "hourly", self.cfg)

    # ------------------------------------------------------------- daily
    def daily(self, period: str = "latest-day", codes=tuple(DAILY),
              first: dt.date | None = None, last: dt.date | None = None) -> dict:
        """Official daily values (2, 5, 19, 20) for every active station, labelled with
        the CASE convention (date of to - 1 s)."""
        rows = defaultdict(list)
        for c in codes:
            for st, values in self._per_station(DAILY[c], period, self.stations(DAILY[c])):
                seen = set()
                for v in values:
                    x = self._ok(v)
                    if x is None or v.get("to") is None:
                        continue
                    day = daily_label(v["to"])
                    if (first and day < first) or (last and day > last) or day in seen:
                        continue
                    seen.add(day)
                    rows[(c, day)].append(self._row(st, x))
        return self._write(rows, "daily", self.cfg)
