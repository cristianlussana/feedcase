"""Met Office (UK), live stream `ukmo` (decided 29 Dec 2026; step 0 the same day, docs/providers.md).

1. AWS bucket `met-office-land-observations-data` (1-minute data, CC BY-SA 4.0, no account, files
   kept ~7 days): one "|"-separated CSV per station and hour,
   `<available>_<from>_<to>/<station>_automatic_weather_station_<uuid>.csv`, uploaded ~1 h after the
   hour, some days later. `<available>` is always (H+1):59 for the minutes H:00-H:59. Several files
   for a station and hour are possible (merged by minute). `_qc` columns hold JSON
   ({"good": []} or {"suspect": ["1 case(s) of \\"...\\""]}).
   Values of hour H (UTC), CASE standard:
     TA, UU       the minute H:00
     FF           mean of the 10 minutes ending at H:00 (knots -> m/s); DD their vector mean
     RR_1         sum of the 60 minutes ending at H:00
     TAX_1, TAN_1 max and min of the same 60 minute means
   Minutes needed: 9 of 10 and 54 of 60 (frac 0.9, as the daily windows).
   Minute stamps are taken as the end of the minute (not documented; at most one minute).
2. DataHub Land Observations API (free, `apikey` header, 360 calls per day): PR (mean sea level,
   whole hPa) and FG, which the bucket lacks. One call per station, last 48 h.
   A value labelled H was measured at H-10 min or, at some stations, H+40 min (step 0). The offset of
   every station is found by matching its temperatures with the bucket's minutes; the value goes to
   the nearest hour. A station whose offset is not certain is left out.

Station ids (feedcase/data/ukmo_stations.csv, never change an id): UKMO<src_id>, the MIDAS station
number, so that the MIDAS history gets the same ids; UKMO<src_id>b for a second set of sensors at the
same place (names ending in _b); UKMO<name> for the few stations without a MIDAS Open number.

Suspect values: relative humidity above 100 % (sensors reach 100.7) -> 100; the messages "dew point
above temperature" and "missing previous data" do not reject a value; range, step, spike and
persistence checks do.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import logging
import math
import re
import statistics
import xml.etree.ElementTree as ET
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

from ..names import hourly_path
from ..stationfile import Row, update_station_file
from .frost import round_case

log = logging.getLogger("feedcase.ukmo")

BUCKET = "https://met-office-land-observations-data.s3.eu-west-2.amazonaws.com"
STATIONS = Path(__file__).resolve().parents[1] / "data" / "ukmo_stations.csv"
API = "https://data.hub.api.metoffice.gov.uk/observation-land/1"
KEY = re.compile(r"^(\d{12})_(\d{12})_(\d{12})/(.+?)(?:_automatic_weather_station)?_"
                 r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.csv$")
FIELDS = {"TA": "air_temperature_near_surface_1_minute_mean",
          "UU": "relative_humidity_near_surface_1_minute_mean",
          "FF": "wind_speed_near_surface_1_minute_mean",
          "DD": "wind_direction_near_surface_1_minute_mean",
          "RR": "accumulated_precipitation_1_minute_total"}
AWS_CODES = ("TA", "UU", "FF", "DD", "RR_1", "TAX_1", "TAN_1")
API_CODES = ("PR", "FG")
DECIMALS = {"TA": 1, "UU": 0, "PR": 1, "FF": 1, "DD": 0, "FG": 1, "RR_1": 1, "TAX_1": 1, "TAN_1": 1}
KNOT = 1852 / 3600
MIN1 = dt.timedelta(minutes=1)
HOUR = dt.timedelta(hours=1)
REJECT = re.compile(r"range check|step check|spike|persistence check")


def _num(text) -> float | None:
    try:
        x = float(text)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def accept(code: str, text: str, qc: str) -> float | None:
    """Value of one minute, or None if missing or rejected by the Met Office checks."""
    x = _num(text)
    if x is None:
        return None
    try:
        flags = json.loads(qc) if qc.strip() else {}
    except ValueError:
        return None
    if set(flags) - {"good", "suspect"}:            # an unknown flag: not used
        return None
    messages = [str(t) for t in flags.get("suspect", [])]
    if code == "UU" and 100 < x <= 105:
        messages = [t for t in messages if "range check" not in t]
        x = 100.0
    if any(REJECT.search(t) for t in messages):
        return None
    return x


def parse_file(content: bytes) -> tuple[float, float, dict]:
    """(lon, lat, {minute: {code: value}}) of one bucket file."""
    lines = content.decode("utf-8-sig", "replace").splitlines()
    head = lines[0].split("|") if lines else []
    col = {c: k for k, c in enumerate(head)}
    lon = lat = None
    out = {}
    for line in lines[1:]:
        f = line.split("|")
        if len(f) != len(head):
            continue
        if lon is None:
            lon, lat = _num(f[col["longitude"]]), _num(f[col["latitude"]])
        t = dt.datetime.strptime(f[col["timestep"]][:16], "%Y-%m-%dT%H:%M")
        vals = {}
        for code, name in FIELDS.items():
            if name in col:
                v = accept(code, f[col[name]], f[col[name + "_qc"]] if name + "_qc" in col else "")
                if v is not None:
                    vals[code] = v
        out[t] = vals
    return lon, lat, out


def hour_values(minutes: dict, hour: dt.datetime) -> dict:
    """CASE values of `hour` from the station's minutes."""
    out = {}
    now = minutes.get(hour, {})
    for code in ("TA", "UU"):
        if code in now:
            out[code] = now[code]
    ten = [minutes.get(hour - k * MIN1, {}) for k in range(10)]
    ff = [m["FF"] for m in ten if "FF" in m]
    if len(ff) >= 9:
        out["FF"] = statistics.fmean(ff) * KNOT
        both = [(m["FF"], math.radians(m["DD"])) for m in ten if "FF" in m and "DD" in m]
        if len(both) >= 9:
            u = sum(f * math.sin(d) for f, d in both)
            v = sum(f * math.cos(d) for f, d in both)
            if math.hypot(u, v) > 1e-6:
                out["DD"] = math.degrees(math.atan2(u, v)) % 360
    sixty = [minutes.get(hour - k * MIN1, {}) for k in range(60)]
    rr = [m["RR"] for m in sixty if "RR" in m]
    if len(rr) >= 54:
        out["RR_1"] = max(0.0, math.fsum(rr))
    ta = [m["TA"] for m in sixty if "TA" in m]
    if len(ta) >= 54:
        out["TAX_1"], out["TAN_1"] = max(ta), min(ta)
    return out


def api_offset(api: dict, minutes: dict) -> int | None:
    """Minutes between the API's label and the true time, from {label: temperature} and the bucket's
    minutes. None unless one offset fits clearly (mean |diff| <= 0.02 K over >= 6 hours, and at
    least 3 times better than any offset more than 2 minutes away)."""
    fits = []
    for off in range(-30, 61):
        d = [abs(v - m["TA"]) for t, v in api.items()
             if "TA" in (m := minutes.get(t + off * MIN1, {}))]
        if len(d) >= 6:
            fits.append((statistics.fmean(d), off))
    if not fits:
        return None
    best, off = min(fits)
    others = [d for d, o in fits if abs(o - off) > 2]
    if best > 0.02 or (others and min(others) < 3 * max(best, 0.005)):
        return None
    return off


class Ukmo:
    stream = "ukmo"

    def __init__(self, cfg, http, dem=None, api_http=None):
        self.cfg, self.http, self.dem, self.api_http = cfg, http, dem, api_http
        self.url = cfg.get("ukmo", "url", BUCKET).rstrip("/")
        self.api_url = cfg.get("ukmo", "api_url", API).rstrip("/")
        self.box = cfg.get("ukmo", "bbox", [-11, 49, 3, 61.5])     # lon_min, lat_min, lon_max, lat_max
        self.parallel = int(cfg.get("ukmo", "parallel", 8))
        self.table = self._table(cfg.get("ukmo", "station_table") or STATIONS)
        self.unknown: set[str] = set()
        self.no_offset: list[str] = []

    # ------------------------------------------------------------- stations
    @staticmethod
    def _table(path) -> dict:
        """Station table (CSV: name,id,src_id,lon,lat,z,geohash; empty = not known)."""
        with open(path, encoding="utf-8", newline="") as f:
            return {r["name"]: r for r in csv.DictReader(f)}

    def meta(self, name: str, lon: float, lat: float) -> tuple:
        """sourceId, lon, lat, z. A station not in the table gets the id UKMO<name>; z missing in
        the table: from the DEM."""
        r = self.table.get(name, {})
        if not r:
            self.unknown.add(name)
        lon2, lat2 = _num(r.get("lon")), _num(r.get("lat"))
        if lon2 is not None and lat2 is not None:
            lon, lat = lon2, lat2
        z = _num(r.get("z"))
        if z is None and self.dem is not None:
            z = self.dem.elevation(lat, lon)
        return r.get("id") or f"UKMO{name}", lon, lat, z

    # ------------------------------------------------------------- bucket
    def listing(self, prefix: str = "") -> list[dict]:
        out, token = [], None
        while True:
            p = {"list-type": "2", "max-keys": "1000"}
            if prefix:
                p["prefix"] = prefix
            if token:
                p["continuation-token"] = token
            root = ET.fromstring(self.http.get(self.url + "/", params=p).content)
            ns = root.tag[:root.tag.index("}") + 1] if root.tag.startswith("{") else ""
            for c in root.findall(ns + "Contents"):
                m = KEY.match(c.findtext(ns + "Key"))
                if m:
                    out.append({"key": m.group(0), "name": m.group(4),
                                "hour": dt.datetime.strptime(m.group(2)[:10], "%Y%m%d%H"),
                                "mod": dt.datetime.strptime(c.findtext(ns + "LastModified")[:19],
                                                            "%Y-%m-%dT%H:%M:%S")})
            token = root.findtext(ns + "NextContinuationToken")
            if not token:
                return out

    def files_of(self, hour: dt.datetime) -> list[dict]:
        """Files with the minutes hour:00 - hour:59 of all stations, late ones included."""
        return self.listing(f"{hour + HOUR:%Y%m%d%H}59_")

    def read(self, files: list[dict]) -> tuple[dict, dict]:
        """{name: {minute: values}}, {name: (lon, lat)} of the stations in the box."""
        def one(f):
            r = self.http.get(f"{self.url}/{quote(f['key'])}")
            return f["name"], (parse_file(r.content) if r.status_code == 200 else None)
        minutes, pos = defaultdict(dict), {}
        with ThreadPoolExecutor(max_workers=self.parallel) as ex:
            for name, res in ex.map(one, sorted(files, key=lambda f: f["mod"])):
                if res is None or res[0] is None or res[1] is None:
                    continue
                lon, lat, mins = res
                if not (self.box[0] <= lon <= self.box[2] and self.box[1] <= lat <= self.box[3]):
                    continue
                pos[name] = (lon, lat)
                for t, v in mins.items():
                    minutes[name].setdefault(t, {}).update(v)
        return minutes, pos

    def _write(self, values: dict, pos: dict, codes) -> dict:
        """values {(name, hour): {code: value}} -> CASE hourly files."""
        rows = defaultdict(list)
        for (name, hour), vals in sorted(values.items()):
            sid, lon, lat, z = self.meta(name, *pos[name])
            for code, x in vals.items():
                if code not in codes:
                    continue
                x = round_case(x, DECIMALS[code])
                if code == "DD" and x == 0:
                    x = 360.0
                rows[(code, hour)].append(Row.from_values(sid, lon, lat, z, x))
        summary = {}
        for (code, hour), rr in sorted(rows.items()):
            path = hourly_path(self.cfg, self.stream, code, hour)
            summary[str(path)] = (len(rr), update_station_file(path, rr))
        return summary

    def hourly(self, a: dt.datetime, b: dt.datetime, codes=AWS_CODES) -> dict:
        """Hours a..b of all stations (reads the bucket files of a-1 h .. b), hour by hour."""
        summary = {}
        before, pos = self.read(self.files_of(a - HOUR))
        h = a
        while h <= b:
            now, p = self.read(self.files_of(h))
            pos.update(p)
            values = {(n, h): v for n, m in now.items() if (v := hour_values({**before.get(n, {}), **m}, h))}
            summary.update(self._write(values, pos, codes))
            before, h = now, h + HOUR
        if self.unknown:
            log.warning("ukmo: stations not in the station table (id = name): %s", " ".join(sorted(self.unknown)))
        return summary

    def late(self, since: dt.datetime, codes=AWS_CODES) -> dict:
        """Station-hours of files uploaded after `since` (catch-up; files can come days late)."""
        files = self.listing()
        have = defaultdict(list)
        for f in files:
            have[(f["name"], f["hour"])].append(f)
        # an hour is written only when its own file is there (as in hourly())
        want = {k for f in files if f["mod"] >= since for d in (0, 1)
                if (k := (f["name"], f["hour"] + d * HOUR)) in have}
        need = {k for n, h in want for k in ((n, h), (n, h - HOUR)) if k in have}
        summary = {}
        by_hour = defaultdict(set)
        for n, h in want:
            by_hour[h].add(n)
        cache = {}
        for h in sorted(by_hour):                 # two hours in memory at a time
            for g in (h - HOUR, h):
                if g not in cache:
                    cache[g] = self.read([f for n, hh in need if hh == g for f in have[(n, hh)]])
            cache = {g: v for g, v in cache.items() if g >= h - HOUR}
            (m0, p0), (m1, p1) = cache[h - HOUR], cache[h]
            values = {(n, h): v for n in by_hour[h]
                      if (v := hour_values({**m0.get(n, {}), **m1.get(n, {})}, h))}
            summary.update(self._write(values, {**p0, **p1}, codes))
        return summary

    # ------------------------------------------------------------- DataHub API
    def api(self, now: dt.datetime, match_hours: int = 12) -> dict:
        """PR and FG of the last 48 h (one call per station with a geohash in the station table)."""
        names = {n: r["geohash"] for n, r in self.table.items() if r.get("geohash")}
        if not names or self.api_http is None:
            log.warning("ukmo API: no station with a geohash or no key; PR and FG not written")
            return {}
        end = now.replace(minute=0, second=0, microsecond=0) - 2 * HOUR
        files = [f for k in range(match_hours) for f in self.files_of(end - k * HOUR) if f["name"] in names]
        minutes, pos = self.read(files)
        values = defaultdict(dict)
        offsets = defaultdict(int)
        for name, geohash in sorted(names.items()):
            if name not in pos:
                continue
            r = self.api_http.get(f"{self.api_url}/{geohash}")
            if r.status_code != 200:
                continue
            # the newest hour can still be replaced (value of H+40): only labels older than 1 h
            obs = {t: o for o in r.json()
                   if (t := dt.datetime.strptime(o["datetime"][:16], "%Y-%m-%dT%H:%M")) <= now - HOUR}
            ta = {t: x for t, o in obs.items() if (x := _num(o.get("temperature"))) is not None}
            off = api_offset(ta, minutes[name])
            if off is None:
                self.no_offset.append(name)
                continue
            offsets[off] += 1
            for t, o in obs.items():
                hour = (t + off * MIN1 + 30 * MIN1).replace(minute=0)
                for code, field in (("PR", "mslp"), ("FG", "wind_gust")):
                    x = _num(o.get(field))
                    if x is not None:
                        values[(name, hour)][code] = x
        log.info("ukmo API: %d stations, offsets (min: stations) %s; no certain offset: %s",
                 len(names), dict(offsets), " ".join(self.no_offset) or "none")
        return self._write(values, pos, API_CODES)


def make_ukmo(cfg, http, dem=None) -> Ukmo:
    """With the DataHub key from [ukmo] credentials (apikey = "..."), if the file exists."""
    from ..http import Http
    api_http = None
    cred = cfg.get("ukmo", "credentials")
    path = Path(cred).expanduser() if cred else None
    if path is not None and path.exists():
        m = re.search(r'^\s*apikey\s*=\s*"?([^"\s]+)"?\s*$', path.read_text(encoding="utf-8"), re.M)
        if m:
            api_http = Http.from_config(cfg)
            api_http.session.headers["apikey"] = m.group(1)
    return Ukmo(cfg, http, dem, api_http)
