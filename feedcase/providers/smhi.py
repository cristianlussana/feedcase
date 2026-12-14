"""SMHI open data (metobs), as CASE v2 (case_realtime_smhi_opendata[_dev].R + gibson).

Hourly parameters: TA 1, DD 3, FF 4, UU 6, RR_1 7, PR 9, FG 21.
- latest-hour: parameter/{p}/station-set/all/period/latest-hour (one request per
  parameter, every station; CASE v2 production script);
- latest-day / latest-months: parameter/{p}.json (active stations) then
  parameter/{p}/station/{key}/period/<period>/data.json for each station (CASE v2 dev
  script, --latest_day / --latest_months).
- corrected-archive: parameter/{p}/station/{key}/period/corrected-archive/data.csv
  (quality-controlled history of a station, ends ~3 months before today; new in CASE
  v3, for the 2026 fill and the backfill). Every station whose period reaches the
  first day asked is used, active or not.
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
import re
import time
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
    to_ms: float | None = None
    active: bool = True


# corrected-archive CSV data lines (`;`-separated, after a header block):
#   hourly: 2026-01-01;06:00:00;-5.0;G;;...
#   daily:  2026-01-01 06:00:01;2026-01-02 06:00:00;2026-01-01;3.4;G;;...
CSV_HOUR = re.compile(r"^(\d{4}-\d\d-\d\d);(\d\d):(\d\d):(\d\d);([^;]*);([^;]*)")
CSV_DAY = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d;(\d{4}-\d\d-\d\d) (\d\d):(\d\d):(\d\d);"
                     r"\d{4}-\d\d-\d\d;([^;]*);([^;]*)")


def parse_archive_hourly(text: str, start: dt.datetime, end: dt.datetime, quality_ok: set):
    """[(hour, value)] at minute 00 within start..end, good quality."""
    out = []
    a, b = start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    for line in text.splitlines():
        if not line[:1].isdigit() or not (a <= line[:10] <= b):
            continue
        m = CSV_HOUR.match(line)
        if not m or m.group(3) != "00" or m.group(4) != "00" or m.group(6) not in quality_ok:
            continue
        v = _f(m.group(5))
        if v is None:
            continue
        t = dt.datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H")
        if start <= t <= end:
            out.append((t, v))
    return out


def parse_archive_daily(text: str, first: dt.date, last: dt.date, quality_ok: set):
    """[(CASE day, value)]: day = date of (to - 1 s), as for the JSON daily values."""
    out = []
    for line in text.splitlines():
        if not line[:1].isdigit():
            continue
        m = CSV_DAY.match(line)
        if not m or m.group(6) not in quality_ok:
            continue
        v = _f(m.group(5))
        if v is None:
            continue
        to = dt.datetime.strptime(f"{m.group(1)} {m.group(2)}:{m.group(3)}:{m.group(4)}", "%Y-%m-%d %H:%M:%S")
        day = (to - dt.timedelta(seconds=1)).date()
        if first <= day <= last:
            out.append((day, v))
    return out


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
                   _f(s.get("height")), _f(s.get("to")), bool(s.get("active", True)))


class Smhi:
    def __init__(self, cfg, http):
        self.cfg = cfg
        self.http = http
        self.url = cfg.get("smhi", "url", "https://opendata-download-metobs.smhi.se/api/version/1.0")
        self.parallel = int(cfg.get("smhi", "parallel", 4))
        self.quality_ok = set(cfg.get("smhi", "quality_ok", ["G", "Y", ""]))
        self.only: set[str] | None = None      # restrict per-station requests (tests, checks)
        self.failed: list[tuple[int, str]] = []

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

    def stations(self, param: int, since: dt.datetime | None = None,
                 only: set[str] | None = None) -> list[Station]:
        """Stations of a parameter (parameter/{p}.json): the active ones, or with `since`
        every station whose period ends at or after `since` (corrected-archive)."""
        d = self._json(f"parameter/{param}.json") or {}
        out = []
        for s in d.get("station", []):
            st = station_from_json(s)
            if only is not None and st.key not in only:
                continue
            if since is None:
                if s.get("active"):
                    out.append(st)
            elif st.active or (st.to_ms is not None and ms_to_utc(st.to_ms) >= since):
                out.append(st)
        return out

    def _per_station(self, param: int, period: str, stations: list[Station]):
        def one(st):
            try:
                d = self._json(f"parameter/{param}/station/{st.key}/period/{period}/data.json")
            except Exception as exc:                   # one station must not stop the rest
                log.warning("SMHI %s station %s: %s", param, st.key, exc)
                self.failed.append((param, st.key))
                return st, []
            return st, (d or {}).get("value") or []
        with ThreadPoolExecutor(max_workers=self.parallel) as ex:
            yield from ex.map(one, stations)

    def _archive(self, param: int, stations: list[Station], parse):
        """corrected-archive CSV per station; yields (station, parse(text))."""
        def one(st):
            try:
                resp = self.http.get(f"{self.url}/parameter/{param}/station/{st.key}"
                                     "/period/corrected-archive/data.csv")
            except Exception as exc:                   # one station must not stop the rest
                log.warning("SMHI %s station %s corrected-archive: %s", param, st.key, exc)
                self.failed.append((param, st.key))
                return st, []
            if resp.status_code == 404:
                return st, []
            resp.encoding = "utf-8"
            return st, parse(resp.text)
        with ThreadPoolExecutor(max_workers=self.parallel) as ex:
            yield from ex.map(one, stations)

    def hourly_period(self, period: str = "latest-day", codes=tuple(HOURLY),
                      start: dt.datetime | None = None, end: dt.datetime | None = None) -> dict:
        """latest-day, latest-months (active stations) or corrected-archive (every station
        reaching `start`; start and end needed); optionally only the hours start..end are
        written. One element at a time (memory)."""
        summary = {}
        for c in codes:
            rows = defaultdict(list)
            t0 = time.monotonic()
            if period == "corrected-archive":
                if start is None or end is None:
                    raise ValueError("SMHI corrected-archive: give the first and last hour")
                sts = self.stations(HOURLY[c], since=start, only=self.only)
                parse = lambda text: parse_archive_hourly(text, start, end, self.quality_ok)
                for st, values in self._archive(HOURLY[c], sts, parse):
                    for t, x in values:
                        rows[(c, t)].append(self._row(st, x))
            else:
                sts = self.stations(HOURLY[c], only=self.only)
                for st, values in self._per_station(HOURLY[c], period, sts):
                    for v in values:
                        x = self._ok(v)
                        if x is None or v.get("date") is None:
                            continue
                        t = ms_to_utc(v["date"])
                        if t.minute or t.second or (start and t < start) or (end and t > end):
                            continue
                        rows[(c, t)].append(self._row(st, x))
            summary.update(self._write(rows, "hourly", self.cfg))
            log.info("SMHI %s %s: %d stations, %d hours, %.0f s", period, c, len(sts), len(rows),
                     time.monotonic() - t0)
        return summary

    # ------------------------------------------------------------- daily
    def daily(self, period: str = "latest-day", codes=tuple(DAILY),
              first: dt.date | None = None, last: dt.date | None = None) -> dict:
        """Official daily values (2, 5, 19, 20), labelled with the CASE convention (date
        of to - 1 s): active stations (latest-day, latest-months) or every station
        reaching `first` (corrected-archive; first and last needed)."""
        summary = {}
        for c in codes:
            rows = defaultdict(list)
            t0 = time.monotonic()
            if period == "corrected-archive":
                if first is None or last is None:
                    raise ValueError("SMHI corrected-archive: give the first and last day")
                since = dt.datetime.combine(first, dt.time())
                sts = self.stations(DAILY[c], since=since, only=self.only)
                parse = lambda text: parse_archive_daily(text, first, last, self.quality_ok)
                for st, values in self._archive(DAILY[c], sts, parse):
                    seen = set()
                    for day, x in values:
                        if day not in seen:
                            seen.add(day)
                            rows[(c, day)].append(self._row(st, x))
            else:
                sts = self.stations(DAILY[c], only=self.only)
                for st, values in self._per_station(DAILY[c], period, sts):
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
            summary.update(self._write(rows, "daily", self.cfg))
            log.info("SMHI daily %s %s: %d stations, %d days, %.0f s", period, c, len(sts), len(rows),
                     time.monotonic() - t0)
        return summary
