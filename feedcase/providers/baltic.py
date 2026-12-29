"""Baltic streams (new in CASE v3, decided 29 Dec 2026; step 0 the same day):

`lt` Lithuania (LHMT, https://api.meteo.lt/v1, JSON, no key): station list (52, code + lat/lon,
    no elevation -> DEM); hourly observations per station and day (`observationTimeUtc` at :00 UTC):
    TA airTemperature, UU relativeHumidity, PR seaLevelPressure, FF windSpeed, DD windDirection,
    FG windGust, RR_1 precipitation. History from about 2017 (404 before).
`lv` Latvia (LVGMC, data.gov.lv CSV, CC0, long format STATION_ID,ABBREVIATION,DATETIME,VALUE in
    UTC): operational file = the last 48 h; archive files = the last 365 days. Values at the
    observation time: TA TDRY, UU RLH, PR PRSL, FF WNS10, DD WNDD10, FG WPGST; hourly aggregates:
    RR_1 HPRAB, TAX_1 HATMX, TAN_1 HATMN. Station list with lon/lat/elevation (GEOGR1/GEOGR2/ELEVATION).
`ee` Estonia (Keskkonnaagentuur, ilmateenistus observations XML): one snapshot of ~154 stations
    (`timestamp` in Unix seconds; written as the hour of the snapshot, floored); no history, no
    catch-up (a missed hour is lost). TA airtemperature, UU relativehumidity, FF windspeed,
    DD winddirection, FG windspeedmax, RR_1 precipitations (total over the last hour). PR not
    written until it is clear whether airpressure is at sea level. No elevation -> DEM.

Values as delivered, rounded half up to the CASE v2 decimals; precipitation -0.1 (trace) -> 0.
Daily values: window files from the hourly files ([aggregate] in the config), as DMI.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import logging
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import defaultdict

from ..names import hourly_path
from ..stationfile import Row, update_station_file
from .frost import round_case

log = logging.getLogger("feedcase.baltic")

DECIMALS = {"TA": 1, "UU": 0, "PR": 1, "FF": 1, "DD": 0, "FG": 1, "RR_1": 1, "TAX_1": 1, "TAN_1": 1}
LT_FIELDS = {"TA": "airTemperature", "UU": "relativeHumidity", "PR": "seaLevelPressure",
             "FF": "windSpeed", "DD": "windDirection", "FG": "windGust", "RR_1": "precipitation"}
LV_FIELDS = {"TA": "TDRY", "UU": "RLH", "PR": "PRSL", "FF": "WNS10", "DD": "WNDD10", "FG": "WPGST",
             "RR_1": "HPRAB", "TAX_1": "HATMX", "TAN_1": "HATMN"}
EE_FIELDS = {"TA": "airtemperature", "UU": "relativehumidity", "FF": "windspeed",
             "DD": "winddirection", "FG": "windspeedmax", "RR_1": "precipitations"}
LV_URL = "https://data.gov.lv/dati/dataset/40d80be5-0c09-47c4-80f3-fad4bec19f33/resource"
LV_FILES = {"stations": "c32c7afd-0d05-44fd-8b24-1de85b4bf11d/download/meteo_stacijas.csv",
            "oper": "17460efb-ae99-4d1d-8144-1068f184b05f/download/meteo_operativie_dati.csv",
            "arch_fakt": "339f73e4-20cf-4cea-be65-dcfd4b3b742c/download/meteo_arhiva_dati_fakt.csv",
            "arch_max": "ecc62e27-2071-483c-bca9-5e53d979faa8/download/meteo_arhiva_dati_max.csv"}


def _num(v) -> float | None:
    if v is None:
        return None
    try:
        x = float(str(v).strip())
    except ValueError:
        return None
    return None if x != x else x


def _value(code: str, v) -> float | None:
    x = _num(v)
    if x is None:
        return None
    if code == "RR_1" and abs(x + 0.1) < 1e-9:
        x = 0.0
    return round_case(x, DECIMALS[code])


def ascii_id(text: str) -> str:
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "_", t).strip("_")


class _Base:
    stream = ""

    def __init__(self, cfg, http, dem=None):
        self.cfg, self.http, self.dem = cfg, http, dem

    def z(self, lat, lon):
        if self.dem is None or lat is None or lon is None:
            return None
        return self.dem.elevation(float(lat), float(lon))

    def _write(self, rows: dict) -> dict:
        summary = {}
        for (code, when), rr in sorted(rows.items()):
            rr = list({r.sourceId: r for r in rr}.values())
            if rr:
                path = hourly_path(self.cfg, self.stream, code, when)
                summary[str(path)] = (len(rr), update_station_file(path, rr))
        return summary


class Lithuania(_Base):
    stream = "lt"

    def __init__(self, cfg, http, dem=None):
        super().__init__(cfg, http, dem)
        self.url = cfg.get("lt", "url", "https://api.meteo.lt/v1").rstrip("/")
        self._stations = None
        self._z = {}

    def stations(self) -> list[dict]:
        if self._stations is None:
            self._stations = self.http.get(f"{self.url}/stations").json()
        return self._stations

    def day(self, code: str, day: dt.date) -> list[dict]:
        r = self.http.get(f"{self.url}/stations/{code}/observations/{day:%Y-%m-%d}")
        if r.status_code == 404:
            return []
        d = r.json()
        return d.get("observations", []) if isinstance(d, dict) else []

    def hourly(self, a: dt.datetime, b: dt.datetime, codes=tuple(LT_FIELDS)) -> dict:
        rows = defaultdict(list)
        days = [a.date() + dt.timedelta(days=k) for k in range((b.date() - a.date()).days + 1)]
        for s in self.stations():
            lat, lon = s["coordinates"]["latitude"], s["coordinates"]["longitude"]
            if s["code"] not in self._z:
                self._z[s["code"]] = self.z(lat, lon)
            for day in days:
                for o in self.day(s["code"], day):
                    t = dt.datetime.strptime(o["observationTimeUtc"], "%Y-%m-%d %H:%M:%S")
                    if t.minute or not (a <= t <= b):
                        continue
                    for code in codes:
                        v = _value(code, o.get(LT_FIELDS[code]))
                        if v is not None:
                            rows[(code, t)].append(Row.from_values(f"LT{s['code']}", lon, lat,
                                                                   self._z[s["code"]], v))
        return self._write(rows)


class Latvia(_Base):
    stream = "lv"

    def __init__(self, cfg, http, dem=None):
        super().__init__(cfg, http, dem)
        self.url = cfg.get("lv", "url", LV_URL).rstrip("/")
        self.oper_hours = int(cfg.get("lv", "oper_hours", 47))
        self._stations = None

    def _csv(self, key: str) -> list[dict]:
        r = self.http.get(f"{self.url}/{LV_FILES[key]}")
        text = r.content.decode("utf-8-sig", errors="replace")
        return list(csv.DictReader(io.StringIO(text)))

    def stations(self) -> dict:
        if self._stations is None:
            out = {}
            for r in self._csv("stations"):
                lon, lat = _num(r.get("GEOGR1")), _num(r.get("GEOGR2"))
                if lon is None or lat is None:
                    continue
                out[r["STATION_ID"].strip()] = (lon, lat, _num(r.get("ELEVATION")))
            self._stations = out
        return self._stations

    def hourly(self, a: dt.datetime, b: dt.datetime, codes=tuple(LV_FIELDS), now: dt.datetime | None = None) -> dict:
        """Operational file (last 48 h) when a is recent, else the two archive files (last 365 days)."""
        now = now or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        keys = ["oper"] if a >= now - dt.timedelta(hours=self.oper_hours) else ["arch_fakt", "arch_max"]
        want = {LV_FIELDS[c]: c for c in codes}
        st = self.stations()
        rows = defaultdict(list)
        missing = set()
        for key in keys:
            for r in self._csv(key):
                code = want.get(r.get("ABBREVIATION", "").strip())
                if code is None:
                    continue
                t = dt.datetime.strptime(r["DATETIME"].strip(), "%Y.%m.%d %H:%M:%S")
                if t.minute or not (a <= t <= b):
                    continue
                sid = r["STATION_ID"].strip()
                if sid not in st:
                    missing.add(sid)
                    continue
                v = _value(code, r.get("VALUE"))
                if v is None:
                    continue
                lon, lat, z = st[sid]
                rows[(code, t)].append(Row.from_values(f"LV{sid}", lon, lat, z, v))
        if missing:
            log.warning("Latvia: stations not in the station list (not written): %s", " ".join(sorted(missing)))
        return self._write(rows)


class Estonia(_Base):
    stream = "ee"

    def __init__(self, cfg, http, dem=None):
        super().__init__(cfg, http, dem)
        self.url = cfg.get("ee", "url", "https://www.ilmateenistus.ee/ilma_andmed/xml/observations.php")

    def hourly(self, a: dt.datetime, b: dt.datetime, codes=tuple(EE_FIELDS)) -> dict:
        """The current snapshot only; written for its hour (floored) if that hour is in a..b."""
        r = self.http.get(self.url)
        root = ET.fromstring(r.content)
        t = dt.datetime.fromtimestamp(int(root.get("timestamp")), dt.timezone.utc).replace(
            tzinfo=None, minute=0, second=0, microsecond=0)
        if not (a <= t <= b):
            log.info("Estonia: snapshot hour %s outside %s..%s", t, a, b)
            return {}
        rows = defaultdict(list)
        for s in root.findall("station"):
            f = {c.tag: (c.text or "").strip() for c in s}
            lon, lat = _num(f.get("longitude")), _num(f.get("latitude"))
            if lon is None or lat is None:
                continue
            sid = "EE" + (f["wmocode"] if f.get("wmocode") else ascii_id(f.get("name", "")))
            z = None
            for code in codes:
                v = _value(code, f.get(EE_FIELDS[code]) or None)
                if v is None:
                    continue
                if z is None:
                    z = self.z(lat, lon)
                rows[(code, t)].append(Row.from_values(sid, round(lon, 5), round(lat, 5), z, v))
        return self._write(rows)


def make_baltic(name: str, cfg, http, dem=None):
    return {"lt": Lithuania, "lv": Latvia, "ee": Estonia}[name](cfg, http, dem)
