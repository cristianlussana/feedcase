"""Rain gauges of the UK environment agencies: streams `ea` (Environment Agency, England) and `sepa`
(Scottish Environment Protection Agency). Decided 30 Dec 2026; checks: step 0 of 29 Dec 2026.
Only precipitation: hourly RR_1 and the agencies' own daily totals.

EA, no key, Open Government Licence; 15-minute totals, stamp = end of the period (UTC):
  live      flood-monitoring/data/readings?parameter=rainfall&date=D  all gauges of a day (~88 000 rows,
            no `_limit`, else the reply is cut), not quality controlled, with absurd values (2e7 mm)
  archive   hydrology/data/readings.json?observedProperty=rainfall&period=900&date=D  the same values with a
            quality flag, fewer gauges, current to the same day, back to the oldest gauges
  Live runs read the live service, catch-ups both (a value flagged Suspect or Missing is dropped),
  the history (download) the archive. RR_1 = the four totals of the hour, all four needed.
  Id EA<stationReference>, the same in both services.
SEPA, KiWIS service, no key needed (5000 credits per day, 1 credit per 1000 values, at most 300 000 values
per request). The credits are counted per IP address, or per user when a Referer header names the user, which
SEPA recommends ([sepa] referer):
  ts_path=1/*/RE/Hour.Total  hourly totals of all gauges in one request, stamp = end of the hour; quality code
              150 (suspect) is dropped
  Id SEPA<station_no>.
Daily totals: both 09->09 UTC dated by the start day -> RR_09to09 of the next day (end-day label). They do
not match the CASE window 06->06, so they are kept apart; RR_06to06 comes from the hourly files.

Values below 0 or above 60 mm in 15 min, 120 mm in 1 h, 400 mm in 1 day are dropped (above the UK records).
Elevation: from the DEM (neither service gives it for all gauges).
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import re
from collections import defaultdict

from ..names import daily_path, hourly_path
from ..stationfile import Row, update_station_file
from .frost import round_case

log = logging.getLogger("feedcase.ukrain")

EA_LIVE = "https://environment.data.gov.uk/flood-monitoring"
EA_ARCHIVE = "https://environment.data.gov.uk/hydrology"
SEPA_URL = "https://timeseries.sepa.org.uk/KiWIS/KiWIS"
MAX_15MIN, MAX_HOUR, MAX_DAY = 60.0, 120.0, 400.0
WINDOW = "09to09"
LIVE_MEASURE = re.compile(r"/measures/(.+?)-rainfall-.*-t-15_min-mm$")
BAD_QUALITY = {"Suspect", "Missing"}
SEPA_SUSPECT = 150                       # 50 good, 100 estimated, 140 provisional, 200 and 254 unchecked
HOUR, DAY = dt.timedelta(hours=1), dt.timedelta(days=1)
QUARTER = dt.timedelta(minutes=15)


def _num(x, top: float) -> float | None:
    """A plausible total, or None."""
    if isinstance(x, bool) or not isinstance(x, (int, float, str)):
        return None
    try:
        v = float(x)
    except ValueError:
        return None
    return v if math.isfinite(v) and 0 <= v <= top else None


def _time(text: str) -> dt.datetime:
    return dt.datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")


def _days(a: dt.date, b: dt.date):
    while a <= b:
        yield a
        a += DAY


def _complete(item: dict) -> bool:
    """EA daily total usable. Old totals (seen 1965-2004, 31 Dec 2026) come without the share of valid values:
    valid = invalid = missing = 0 and always "Incomplete", also with quality Good: there the quality flag decides."""
    if item.get("completeness") == "Complete":
        return True
    return all(str(item.get(k)) == "0" for k in ("valid", "invalid", "missing"))


class _Rain:
    stream = ""

    def __init__(self, cfg, http, dem=None):
        self.cfg, self.http, self.dem = cfg, http, dem
        self.dropped = 0                 # values outside the limits or flagged by the agency

    def _row(self, sid: str, lon: float, lat: float, value: float) -> Row:
        z = self.dem.elevation(lat, lon) if self.dem is not None else None
        return Row.from_values(sid, lon, lat, z, round_case(value, 1))

    def _write_hours(self, values: dict) -> dict:
        """{hour: {id: (lon, lat, mm)}} -> RR_1 files."""
        summary = {}
        for hour, st in sorted(values.items()):
            if st:
                path = hourly_path(self.cfg, self.stream, "RR_1", hour)
                rows = [self._row(s, *v) for s, v in sorted(st.items())]
                summary[str(path)] = (len(rows), update_station_file(path, rows))
        return summary

    def _write_days(self, values: dict) -> dict:
        """{end day: {id: (lon, lat, mm)}} -> RR_09to09 files."""
        summary = {}
        for day, st in sorted(values.items()):
            if st:
                path = daily_path(self.cfg, self.stream, "RR", day, WINDOW)
                rows = [self._row(s, *v) for s, v in sorted(st.items())]
                summary[str(path)] = (len(rows), update_station_file(path, rows))
        return summary


class Ea(_Rain):
    stream = "ea"

    def __init__(self, cfg, http, dem=None):
        super().__init__(cfg, http, dem)
        self.live_url = cfg.get("ea", "live_url", EA_LIVE).rstrip("/")
        self.archive_url = cfg.get("ea", "archive_url", EA_ARCHIVE).rstrip("/")
        self._pos = None                 # reference -> (lon, lat)
        self._measure = {}               # archive measure -> reference

    # ------------------------------------------------------------- stations
    def positions(self) -> dict:
        """Positions of both services by station reference (archive first: more decimals)."""
        if self._pos is not None:
            return self._pos
        pos = {}
        items = self.http.get(f"{self.archive_url}/id/stations.json",
                              {"observedProperty": "rainfall", "_limit": 20000}).json()["items"]
        for s in items:
            ref = str(s.get("stationReference") or s.get("wiskiID") or "").strip()
            if not ref or not isinstance(s.get("lat"), (int, float)) or not isinstance(s.get("long"), (int, float)):
                continue
            pos.setdefault(ref, (float(s["long"]), float(s["lat"])))
            for m in s.get("measures", []):
                self._measure[str(m.get("@id", "")).rsplit("/", 1)[-1]] = ref
        items = self.http.get(f"{self.live_url}/id/stations", {"parameter": "rainfall", "_limit": 10000}).json()["items"]
        for s in items:
            ref = str(s.get("stationReference") or "").strip()
            if ref and isinstance(s.get("lat"), (int, float)) and isinstance(s.get("long"), (int, float)):
                pos.setdefault(ref, (float(s["long"]), float(s["lat"])))
        self._pos = {r: p for r, p in pos.items() if ";" not in r}
        return self._pos

    # ------------------------------------------------------------- readings
    def live(self, day: dt.date) -> dict:
        """{(reference, stamp): mm} of one day; absurd values as None."""
        items = self.http.get(f"{self.live_url}/data/readings",
                              {"parameter": "rainfall", "date": day.isoformat()}).json()["items"]
        out = {}
        for i in items:
            m = LIVE_MEASURE.search(str(i.get("measure", "")))
            if m:
                v = _num(i.get("value"), MAX_15MIN)
                self.dropped += v is None
                out.setdefault((m.group(1), _time(i["dateTime"])), v)
        return out

    def _archive_items(self, day: dt.date, period: int) -> list[dict]:
        r = self.http.get(f"{self.archive_url}/data/readings.json",
                          {"observedProperty": "rainfall", "period": period, "date": day.isoformat(),
                           "_limit": 500000})
        return r.json()["items"] if r.status_code == 200 else []

    def _ref(self, item: dict) -> str | None:
        m = item.get("measure")
        m = m.get("@id", "") if isinstance(m, dict) else str(m or "")
        return self._measure.get(m.rsplit("/", 1)[-1])

    def archive(self, day: dt.date) -> dict:
        """As live(), from the archive; values flagged Suspect or Missing as None."""
        self.positions()
        out = {}
        for i in self._archive_items(day, 900):
            ref = self._ref(i)
            if ref is None:
                continue
            v = None if i.get("quality") in BAD_QUALITY else _num(i.get("value"), MAX_15MIN)
            self.dropped += v is None
            out.setdefault((ref, _time(i["dateTime"])), v)
        return out

    # ------------------------------------------------------------- products
    def hourly(self, a: dt.datetime, b: dt.datetime, source: str = "live") -> dict:
        """RR_1 of the hours a..b. source: live, archive or both (the archive's value and flag win)."""
        if source not in ("live", "archive", "both"):
            raise ValueError(f"EA source {source!r}")
        pos = self.positions()
        summary, before = {}, {}
        first = (a - 3 * QUARTER).date()
        for day in _days(first, b.date()):          # one day (+ the last hour of the day before) at a time
            now = self.live(day) if source != "archive" else {}
            if source != "live":
                now.update(self.archive(day))
            data = {**before, **now}
            hours = defaultdict(dict)
            refs = {r for r, _ in data}
            for k in range(24):
                h = dt.datetime.combine(day, dt.time(k))
                if not a <= h <= b:
                    continue
                for ref in refs:
                    v = [data.get((ref, h - j * QUARTER)) for j in range(4)]
                    if ref in pos and None not in v and (x := math.fsum(v)) <= MAX_HOUR:
                        hours[h][f"EA{ref}"] = (*pos[ref], x)
            summary.update(self._write_hours(hours))
            before = {k: v for k, v in now.items() if k[1].hour == 23}
        if self.dropped:
            log.info("ea: %d 15-minute values dropped (limits or quality flag)", self.dropped)
        return summary

    def daily(self, a: dt.date, b: dt.date) -> dict:
        """RR_09to09 of the end days a..b: the EA daily total dated a-1..b-1, only complete days."""
        pos = self.positions()
        out = defaultdict(dict)
        for day in _days(a, b):
            for i in self._archive_items(day - DAY, 86400):
                ref = self._ref(i)
                v = _num(i.get("value"), MAX_DAY)
                if ref in pos and v is not None and _complete(i) \
                        and i.get("quality") not in BAD_QUALITY:
                    out[day].setdefault(f"EA{ref}", (*pos[ref], v))
        return self._write_days(out)


class Sepa(_Rain):
    stream = "sepa"

    def __init__(self, cfg, http, dem=None):
        super().__init__(cfg, http, dem)
        self.url = cfg.get("sepa", "url", SEPA_URL)
        self.block = dt.timedelta(days=int(cfg.get("sepa", "days_per_request", 10)))
        who = str(cfg.get("sepa", "referer", "") or "")
        self.headers = {"Referer": who} if who else None

    def _series(self, name: str, a: dt.datetime, b: dt.datetime, top: float) -> dict:
        """{stamp: {id: (lon, lat, mm)}} for a <= stamp <= b, all gauges in one request."""
        d = self.http.get(self.url, {
            "service": "kisters", "type": "queryServices", "datasource": "0", "format": "json",
            "request": "getTimeseriesValues", "ts_path": f"1/*/RE/{name}", "metadata": "true",
            "returnfields": "Timestamp,Value,Quality Code",
            "from": f"{a:%Y-%m-%dT%H:%M:%SZ}", "to": f"{b:%Y-%m-%dT%H:%M:%SZ}"}, headers=self.headers).json()
        if not isinstance(d, list):
            raise RuntimeError(f"SEPA: {d.get('code')} {d.get('message')}" if isinstance(d, dict) else "SEPA: no list")
        out = defaultdict(dict)
        # some gauges have two series: the one with more values first
        for s in sorted(d, key=lambda s: -len(s.get("data") or [])):
            try:
                lon, lat = float(s["station_longitude"]), float(s["station_latitude"])
            except (KeyError, TypeError, ValueError):
                continue
            no = str(s.get("station_no") or "").strip()
            if not no or ";" in no:
                continue
            for row in s.get("data") or []:
                t = _time(row[0])
                if row[1] is None or not a <= t <= b:
                    continue
                v = None if len(row) > 2 and row[2] == SEPA_SUSPECT else _num(row[1], top)
                if v is None:
                    self.dropped += 1
                    continue
                out[t].setdefault(f"SEPA{no}", (lon, lat, v))
        return out

    def hourly(self, a: dt.datetime, b: dt.datetime) -> dict:
        summary = {}
        while a <= b:
            e = min(b, a + self.block - HOUR)
            got = self._series("Hour.Total", a, e, MAX_HOUR)
            summary.update(self._write_hours({t: v for t, v in got.items() if t.minute == 0}))
            a = e + HOUR
        if self.dropped:
            log.info("sepa: %d hourly values dropped (limits or quality code)", self.dropped)
        return summary

    def daily(self, a: dt.date, b: dt.date) -> dict:
        """RR_09to09 of the end days a..b (SEPA stamps the day by its start, 09 UTC of the day before)."""
        nine = dt.time(9)
        summary = {}
        while a <= b:
            e = min(b, a + 30 * DAY)
            got = self._series("HDay.Total", dt.datetime.combine(a - DAY, nine), dt.datetime.combine(e - DAY, nine), MAX_DAY)
            summary.update(self._write_days({t.date() + DAY: v for t, v in got.items() if t.time() == nine}))
            a = e + DAY
        return summary


def make_ukrain(name: str, cfg, http, dem=None):
    return {"ea": Ea, "sepa": Sepa}[name](cfg, http, dem)
