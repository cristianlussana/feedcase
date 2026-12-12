"""FMI open data (WFS), as CASE v2 (case_realtime_fmi_opendata_store?.R + gibson).

Hourly: stored query fmi::observations::weather::multipointcoverage (10-minute data),
only values at minute 00 are kept.
  TA t2m, RR_1 r_1h, FF ws_10min, DD wd_10min, FG wg_10min, UU rh, PR p_sea.
Daily: stored query fmi::observations::weather::daily::multipointcoverage, values
stamped S 00:00: tday -> TAM_S, tmin -> TAN_S, tmax -> TAX_S (18->18 ending S),
rrday -> RR_{S+1} (FMI's rrday of day S covers S 06 -> S+1 06; CASE labels by the
end day, CASE v2 timeOffset +1 day).
Values: NaN = missing; no quality codes (all kept); RR_1 and RR = -1 (no
precipitation) -> 0. Station id FMI<fmisid>:fmi; lon/lat from the response; z from
the station list (CASE v2 file), else from the DEM, else NA.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from ..names import daily_path, hourly_path
from ..stationfile import Row, update_station_file

log = logging.getLogger("feedcase.fmi")

NS = {"gml": "http://www.opengis.net/gml/3.2",
      "gmlcov": "http://www.opengis.net/gmlcov/1.0",
      "swe": "http://www.opengis.net/swe/2.0",
      "target": "http://xml.fmi.fi/namespace/om/atmosphericfeatures/1.1"}

HOURLY = {"TA": "t2m", "RR_1": "r_1h", "FF": "ws_10min", "DD": "wd_10min",
          "FG": "wg_10min", "UU": "rh", "PR": "p_sea"}
DAILY = {"TAM": "tday", "RR": "rrday", "TAN": "tmin", "TAX": "tmax"}
DAILY_SHIFT = {"TAM": 0, "TAN": 0, "TAX": 0, "RR": 1}      # days added to the FMI stamp
NEG1_TO_0 = ("RR_1", "RR")
Q_HOURLY = "fmi::observations::weather::multipointcoverage"
Q_DAILY = "fmi::observations::weather::daily::multipointcoverage"


class FmiError(RuntimeError):
    pass


@dataclass
class Record:
    fmisid: str
    lat: str
    lon: str
    time: dt.datetime
    values: dict[str, float | None]


def read_station_list(path: str | Path) -> dict[str, float]:
    """CASE v2 FMI station list (tab separated, header Name, FMISID, ..., Elevation, ...;
    header names may end with spaces) -> {fmisid: elevation}; rows without a numeric
    elevation are left out (as gibson)."""
    lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    head = [h.strip() for h in lines[0].split("\t")]
    try:
        i_id, i_z = head.index("FMISID"), head.index("Elevation")
    except ValueError as exc:
        raise FmiError(f"{path}: no FMISID/Elevation columns in {head}") from exc
    out = {}
    for line in lines[1:]:
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) <= max(i_id, i_z):
            continue
        try:
            out[str(int(float(parts[i_id])))] = float(parts[i_z])
        except ValueError:
            continue
    return out


def parse_multipointcoverage(xml: bytes) -> list[Record]:
    """Parse an FMI multipointcoverage response into records (one per station and time)."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise FmiError(f"response is not XML: {exc}; starts with {xml[:200]!r}") from exc
    if root.tag.endswith("ExceptionReport"):
        text = " | ".join(t.text.strip() for t in root.iter() if t.text and t.text.strip())
        raise FmiError(f"FMI exception: {text[:500]}")
    # station positions: gml:Point id="point-<fmisid>" with gml:pos "lat lon"
    pos2id: dict[tuple[str, str], str] = {}
    for p in root.iter("{%s}Point" % NS["gml"]):
        pid = p.get("{%s}id" % NS["gml"], "")
        pos = p.find("gml:pos", NS)
        if pid.startswith("point-") and pos is not None and pos.text:
            lat, lon = pos.text.split()[:2]
            key = (_norm(lat), _norm(lon))
            if key in pos2id and pos2id[key] != pid[6:]:
                log.warning("two FMI stations at %s: %s, %s", key, pos2id[key], pid[6:])
            pos2id[key] = pid[6:]
    fields = [f.get("name") for f in root.iter("{%s}field" % NS["swe"])]
    ptoks = " ".join(t.text or "" for t in root.iter("{%s}positions" % NS["gmlcov"])).split()
    vtoks = " ".join(t.text or "" for t in
                     root.iter("{%s}doubleOrNilReasonTupleList" % NS["gml"])).split()
    nrow = len(ptoks) // 3
    if nrow * 3 != len(ptoks) or len(vtoks) != nrow * len(fields):
        raise FmiError(f"cannot pair positions and values ({len(ptoks)} position tokens, "
                       f"{len(vtoks)} value tokens, {len(fields)} fields)")
    records = []
    for r in range(nrow):
        lat, lon, t = ptoks[3 * r], ptoks[3 * r + 1], ptoks[3 * r + 2]
        sid = pos2id.get((_norm(lat), _norm(lon)))
        if sid is None:
            log.warning("FMI position %s %s matches no station, skipped", lat, lon)
            continue
        vals = {}
        for k, f in enumerate(fields):
            x = float(vtoks[r * len(fields) + k])
            vals[f] = None if math.isnan(x) else x
        when = dt.datetime.fromtimestamp(int(float(t)), dt.timezone.utc).replace(tzinfo=None)
        records.append(Record(sid, lat, lon, when, vals))
    return records


def _norm(text: str) -> str:
    return repr(float(text))


class Fmi:
    def __init__(self, cfg, http, dem=None):
        self.cfg = cfg
        self.http = http
        self.url = cfg.get("fmi", "url", "https://opendata.fmi.fi/wfs")
        self.bbox = cfg.get("fmi", "bbox", "19.09,59.3,31.59,70.13")
        self.max_hours = int(cfg.get("fmi", "max_hours", 24))
        self.max_days = int(cfg.get("fmi", "max_days", 366))
        self.dem = dem
        sl = cfg.get("fmi", "station_list")
        self.elev: dict[str, float] = {}
        if sl and Path(sl).exists():
            self.elev = read_station_list(sl)
        else:
            log.warning("FMI station list not found (%s): elevations from the DEM only", sl)
        self.no_elev: set[str] = set()

    def z(self, rec: Record) -> float | None:
        if rec.fmisid in self.elev:
            return self.elev[rec.fmisid]
        self.no_elev.add(rec.fmisid)
        if self.dem is not None:
            return self.dem.elevation(float(rec.lat), float(rec.lon))
        return None

    def _query(self, query: str, params: list[str], start: dt.datetime, end: dt.datetime) -> list[Record]:
        p = {"request": "GetFeature", "storedquery_id": query, "bbox": self.bbox,
             "parameters": ",".join(params),
             "starttime": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "endtime": end.strftime("%Y-%m-%dT%H:%M:%SZ")}
        resp = self.http.get(self.url, params=p)
        if resp.status_code == 404:
            return []
        return parse_multipointcoverage(resp.content)

    def _row(self, rec: Record, value: float, code: str) -> Row:
        if code in NEG1_TO_0 and value == -1:
            value = 0.0
        return Row.from_values(f"FMI{rec.fmisid}:fmi", float(rec.lon), float(rec.lat),
                               self.z(rec), value)

    def hourly(self, start: dt.datetime, end: dt.datetime, codes=tuple(HOURLY)) -> dict:
        """Download hours start..end (inclusive, UTC, whole hours) and merge into files."""
        summary = {}
        t0 = start
        while t0 <= end:
            t1 = min(end, t0 + dt.timedelta(hours=self.max_hours - 1))
            recs = self._query(Q_HOURLY, [HOURLY[c] for c in codes], t0, t1)
            rows = defaultdict(list)            # (code, hour) -> rows
            seen = set()
            for rec in recs:
                if rec.time.minute or rec.time.second or not (t0 <= rec.time <= t1):
                    continue
                for c in codes:
                    v = rec.values.get(HOURLY[c])
                    if v is None or (c, rec.time, rec.fmisid) in seen:
                        continue
                    seen.add((c, rec.time, rec.fmisid))
                    rows[(c, rec.time)].append(self._row(rec, v, c))
            for (c, when), rr in sorted(rows.items()):
                path = hourly_path(self.cfg, "fmi", c, when)
                summary[str(path)] = (len(rr), update_station_file(path, rr))
            t0 = t1 + dt.timedelta(hours=1)
        return summary

    def daily(self, first: dt.date, last: dt.date, codes=tuple(DAILY)) -> dict:
        """Download FMI daily values stamped first..last; write TAM/TAN/TAX on the stamp
        day and RR on the next day (CASE convention)."""
        summary = {}
        d0 = first
        while d0 <= last:
            d1 = min(last, d0 + dt.timedelta(days=self.max_days - 1))
            recs = self._query(Q_DAILY, [DAILY[c] for c in codes],
                               dt.datetime.combine(d0, dt.time()), dt.datetime.combine(d1, dt.time()))
            rows = defaultdict(list)
            seen = set()
            for rec in recs:
                stamp = rec.time.date()
                if rec.time.hour or not (d0 <= stamp <= d1):
                    continue
                for c in codes:
                    v = rec.values.get(DAILY[c])
                    if v is None or (c, stamp, rec.fmisid) in seen:
                        continue
                    seen.add((c, stamp, rec.fmisid))
                    rows[(c, stamp + dt.timedelta(days=DAILY_SHIFT[c]))].append(self._row(rec, v, c))
            for (c, day), rr in sorted(rows.items()):
                path = daily_path(self.cfg, "fmi", c, day)
                summary[str(path)] = (len(rr), update_station_file(path, rr))
            d0 = d1 + dt.timedelta(days=1)
        return summary
