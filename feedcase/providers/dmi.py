"""DMI open data, metObs (raw observations), Denmark: the `dmi` stream (new in CASE v3).

API `https://opendataapi.dmi.dk/v2/metObs/collections/{station,observation}/items`, no key;
one parameter per request; area = the CASE box (bbox). Decisions 18 Dec 2026 (design doc
`case_v3_dmi_design.md`, step 0 on PPI the same day):
- raw metObs only (not climateData: its daily values use the Danish local day);
- every station owner; values written as DMI delivers them (no range checks), rounded to
  the CASE v2 decimals of the element (half up); precipitation trace code -0.1 -> 0;
- a stamp is the end of its period (step 0: precip_past1h at HH = sum of the six 10-min
  values ending at HH).

Hourly (`dmi_Denmark_{EL}_%Y%m%d%H`), value stamped HH:00:
  TA temp_dry, UU humidity, PR pressure_at_sea, FF wind_speed, DD wind_dir (0 = calm),
  FG wind_max (highest 3-s gust in the last 10 min, as FMI wg_10min),
  RR_1 precip_past1h, TAX_1 temp_max_past1h, TAN_1 temp_min_past1h.
Daily (`dmi_Denmark_{TAN,TAX}_%Y%m%d`): from temp_min/max_past12h stamped D 06 and D 18
(18 -> 18 ending D, as Frost), both values needed. No official daily RR (DMI serves no
precip_past24h); RR, TAM, TAMRR come as window files from the hourly files.
Station id DMI<stationId>; lon/lat from the observation; z = stationHeight of the station
list entry valid at the observation time (NA if none).
"""

from __future__ import annotations

import datetime as dt
import logging
from collections import defaultdict

from ..names import daily_path, hourly_path
from ..stationfile import Row, update_station_file
from .frost import round_case, ts

log = logging.getLogger("feedcase.dmi")

HOURLY = {"TA": "temp_dry", "UU": "humidity", "PR": "pressure_at_sea", "FF": "wind_speed",
          "DD": "wind_dir", "FG": "wind_max", "RR_1": "precip_past1h",
          "TAX_1": "temp_max_past1h", "TAN_1": "temp_min_past1h"}
DECIMALS = {"TA": 1, "UU": 0, "PR": 1, "FF": 1, "DD": 0, "FG": 1, "RR_1": 1, "TAX_1": 1,
            "TAN_1": 1, "TAX": 1, "TAN": 1}
DAILY = {"TAX": ("temp_max_past12h", max), "TAN": ("temp_min_past12h", min)}
PRECIP = ("RR_1",)
TRACE = -0.1


class DmiError(RuntimeError):
    pass


def _time(text: str) -> dt.datetime:
    """'2026-12-16T12:00:00Z' or with +00:00 / fractions -> naive UTC datetime."""
    t = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return t.astimezone(dt.timezone.utc).replace(tzinfo=None) if t.tzinfo else t


class Dmi:
    def __init__(self, cfg, http):
        self.cfg, self.http = cfg, http
        self.url = cfg.get("dmi", "url", "https://opendataapi.dmi.dk/v2/metObs").rstrip("/")
        box = cfg.get("dmi", "bbox", [3, 54, 35, 72])          # lon_min, lat_min, lon_max, lat_max
        self.bbox = ",".join(str(x) for x in box)
        self.limit = int(cfg.get("dmi", "limit", 300000))
        self._stations = None
        self.no_height: set[str] = set()

    # ------------------------------------------------------------- requests
    def _json(self, path: str, params: dict) -> dict:
        resp = self.http.get(f"{self.url}/{path}", params=params)
        if resp.status_code == 404:
            return {}
        try:
            return resp.json()
        except ValueError as exc:
            raise DmiError(f"DMI {path}: reply is not JSON") from exc

    def stations(self) -> dict[str, list[tuple]]:
        """stationId -> [(validFrom, validTo or None, stationHeight)] (present and past entries)."""
        if self._stations is None:
            d = self._json("collections/station/items", {"limit": self.limit})
            out = defaultdict(list)
            for f in d.get("features", []) or []:
                p = f.get("properties", {})
                sid = p.get("stationId")
                if not sid:
                    continue
                vf = _time(p["validFrom"]) if p.get("validFrom") else dt.datetime.min
                vt = _time(p["validTo"]) if p.get("validTo") else None
                out[sid].append((vf, vt, p.get("stationHeight")))
            self._stations = dict(out)
        return self._stations

    def height(self, sid: str, t: dt.datetime):
        entries = self.stations().get(sid, [])
        for vf, vt, h in entries:
            if vf <= t and (vt is None or t < vt):
                return h
        if entries:                                     # nothing valid then: the latest entry
            return max(entries, key=lambda e: e[0])[2]
        self.no_height.add(sid)
        return None

    def observations(self, param: str, a: dt.datetime, b: dt.datetime) -> list[dict]:
        """Every observation of `param` in the box with a <= observed <= b. A reply that
        reaches the limit is asked again in two halves."""
        when = ts(a) if a == b else f"{ts(a)}/{ts(b)}"
        d = self._json("collections/observation/items",
                       {"parameterId": param, "datetime": when, "bbox": self.bbox, "limit": self.limit})
        feats = d.get("features", []) or []
        if len(feats) >= self.limit:
            if b - a <= dt.timedelta(hours=1):
                raise DmiError(f"DMI {param} {when}: {len(feats)} observations, limit {self.limit} reached")
            mid = a + (b - a) / 2
            mid = mid.replace(minute=0, second=0, microsecond=0)
            if mid <= a:
                mid = a + dt.timedelta(hours=1)
            log.info("DMI %s %s: limit reached, asked in two parts", param, when)
            return self.observations(param, a, mid - dt.timedelta(seconds=1)) + self.observations(param, mid, b)
        return feats

    # ------------------------------------------------------------- rows
    def _row(self, code: str, f: dict, t: dt.datetime) -> Row | None:
        p = f.get("properties", {})
        v = p.get("value")
        if v is None or not p.get("stationId"):
            return None
        v = float(v)
        if code in PRECIP and abs(v - TRACE) < 1e-9:
            v = 0.0
        v = round_case(v, DECIMALS[code])
        lon, lat = (f.get("geometry") or {}).get("coordinates", [None, None])[:2]
        return Row.from_values(f"DMI{p['stationId']}", lon, lat, self.height(p["stationId"], t), v)

    @staticmethod
    def _latest(feats):
        """One observation per (station, observed): the one created last."""
        best = {}
        for f in feats:
            p = f.get("properties", {})
            k = (p.get("stationId"), p.get("observed"))
            if k not in best or (p.get("created") or "") > (best[k]["properties"].get("created") or ""):
                best[k] = f
        return best.values()

    def _write(self, rows: dict, kind: str) -> dict:
        summary = {}
        for (code, when), rr in sorted(rows.items()):
            rr = list({r.sourceId: r for r in rr if r is not None}.values())
            if not rr:
                continue
            path = (hourly_path(self.cfg, "dmi", code, when) if kind == "hourly"
                    else daily_path(self.cfg, "dmi", code, when))
            summary[str(path)] = (len(rr), update_station_file(path, rr))
        return summary

    # ------------------------------------------------------------- products
    def hourly(self, a: dt.datetime, b: dt.datetime, codes=tuple(HOURLY)) -> dict:
        """Hourly files for the hours a..b (values stamped HH:00)."""
        rows = defaultdict(list)
        for code in codes:
            for f in self._latest(self.observations(HOURLY[code], a, b)):
                t = _time(f["properties"]["observed"])
                if t.minute or t.second or not (a <= t <= b):
                    continue
                rows[(code, t)].append(self._row(code, f, t))
        return self._write(rows, "hourly")

    def daily(self, first: dt.date, last: dt.date, codes=tuple(DAILY)) -> dict:
        """TAN/TAX of the days first..last from the 12-hour extremes at D 06 and D 18."""
        a = dt.datetime.combine(first, dt.time(6))
        b = dt.datetime.combine(last, dt.time(18))
        rows = defaultdict(list)
        for code in codes:
            param, fun = DAILY[code]
            vals = defaultdict(dict)                    # (station, day) -> {6: f, 18: f}
            for f in self._latest(self.observations(param, a, b)):
                t = _time(f["properties"]["observed"])
                if t.minute or t.second or t.hour not in (6, 18) or f["properties"].get("value") is None:
                    continue
                vals[(f["properties"]["stationId"], t.date())][t.hour] = f
            for (sid, day), fs in vals.items():
                if 6 not in fs or 18 not in fs:
                    continue
                pick = fun(fs.values(), key=lambda f: float(f["properties"]["value"]))
                rows[(code, day)].append(self._row(code, pick, dt.datetime.combine(day, dt.time(18))))
        return self._write(rows, "daily")
