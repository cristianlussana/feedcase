"""Why is a CASE v2 Frost station missing in CASE v3? (feedcase compare --explain)

Reads missing_<D>.csv written by `feedcase compare`, takes the Frost stations with
reason `unknown`, and asks Frost v1 (ranked and base, all levels, sensors and quality
codes, only those stations) for the element and time(s) CASE v3 uses for that file.
Each station gets a label:

  not_in_frost_v1     no series of that element for the station
  no_value            series exist, but no value at the time(s) needed
  qc_dropped          values at sensor 0 and the standard level, but only with quality
                      codes CASE v3 drops (detail: the codes)
  other_level_sensor  values only at another level or sensor (detail: level/sensor)
  too_few             values found, but fewer than CASE v3 needs (RR_010 >= 5 of 6
                      10-minute sums, TAX/TAN both 12-hour values or >= 130 10-minute
                      extremes; detail: how many)
  no_location         a good value, but Frost v1 gives no station location for that time
  present             a good value CASE v3 should have written: a CASE v3 bug to look at
  not_checked         a product not asked here (TAMRR: comes from the hourly TA files;
                      window files)

Outputs next to the compare files: explain_<D>.csv and explain_<D>.txt.
"""

from __future__ import annotations

import csv
import datetime as dt
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from .compare import NAME, station_number
from .providers.frost import (EXTREMES, INSTANT, MIN_10M, PT10M, RR_D, TAM_D, TAN_10, TAN_12,
                              TAX_10, TAX_12, Element, location_at, ts)

log = logging.getLogger("feedcase.explain")

MINUTE = dt.timedelta(minutes=1)
LABELS = ["present", "no_location", "too_few", "qc_dropped", "other_level_sensor", "no_value",
          "not_in_frost_v1", "not_checked"]


@dataclass(frozen=True)
class Need:
    """`element` values at `times` (Frost time strings); at least `count` of them."""
    element: Element
    times: frozenset
    count: int


def needs(kind: str, code: str, stamp: str) -> list[Need] | None:
    """The alternatives CASE v3 uses for one file (any one satisfied is enough);
    None = not checked."""
    if kind == "hour01":
        h = dt.datetime.strptime(stamp, "%Y%m%d%H")
        at = frozenset({ts(h)})
        by_code = {e.code: e for e in INSTANT + EXTREMES}
        tens = frozenset(ts(h - dt.timedelta(minutes=10 * k)) for k in range(6))
        if code in by_code:
            out = [Need(by_code[code], at, 1)]
            if code == "RR_1":
                out.append(Need(PT10M, tens, 5))
            return out
        if code == "TA_010":
            return [Need(Element("TA_010", "air_temperature", 200, 1), at, 1)]
        if code == "RR_010":
            return [Need(PT10M, tens, 5)]
        return None
    d0 = dt.datetime.strptime(stamp, "%Y%m%d")
    if code == "RR":
        return [Need(RR_D, frozenset({ts(d0 + dt.timedelta(hours=6))}), 1)]
    if code == "TAM":
        return [Need(TAM_D, frozenset({ts(d0 + dt.timedelta(hours=23))}), 1)]
    if code in ("TAX", "TAN"):
        e12, e10 = (TAX_12, TAX_10) if code == "TAX" else (TAN_12, TAN_10)
        t12 = frozenset(ts(d0 + dt.timedelta(hours=x)) for x in (6, 18))
        a = d0 - dt.timedelta(hours=6)
        t10 = frozenset(ts(a + dt.timedelta(minutes=10 * k)) for k in range(1, 145))
        return [Need(e12, t12, 2), Need(e10, t10, MIN_10M)]
    return None


def span(times) -> str:
    t = sorted(times)
    if len(t) == 1:
        return t[0]
    end = dt.datetime.strptime(t[-1], "%Y-%m-%dT%H:%M:%SZ") + MINUTE
    return f"{t[0]}/{ts(end)}"


def raw_values(reply: dict) -> list[tuple]:
    """(station, elementid, level, sensor, time, value, qualitycode, location) of every observation."""
    out = []
    for s in (reply or {}).get("data", {}).get("tseries", []) or []:
        h = s.get("header", {})
        hid = h.get("id", {})
        el = h.get("extra", {}).get("element", {}).get("id")
        for o in s.get("observations", []) or []:
            b = o.get("body", {})
            t = o.get("time", "")
            try:
                v = float(b.get("value"))
            except (TypeError, ValueError):
                v = None
            out.append((hid.get("stationid"), el, hid.get("level"), hid.get("sensor"), t, v,
                        b.get("qualitycode"), location_at(h, t)))
    return out


def label(need_list: list[Need], vals: list[tuple], has_series: bool, qok: set) -> tuple[str, str]:
    """Label and detail of one station for one file, from its raw Frost v1 values."""
    if not has_series:
        return "not_in_frost_v1", ""
    order = {x: i for i, x in enumerate(LABELS)}
    best = ("no_value", "")
    for n in need_list:
        e = n.element
        mine = [v for v in vals if v[1] == e.elementid and v[4] in n.times and v[5] is not None]
        std = [v for v in mine if v[3] == 0 and v[2] in (e.level, None)]
        good = [v for v in std if v[6] in qok]
        good_t = {v[4] for v in good}
        if len(good_t) >= n.count:
            located = all(v[7] is not None for v in good)
            cand = ("present", e.elementid) if located else ("no_location", e.elementid)
        elif good:
            cand = ("too_few", f"{e.elementid}: {len(good_t)} of {n.count}")
        elif std:
            codes = sorted({str(v[6]) for v in std})
            cand = ("qc_dropped", f"{e.elementid}: qc " + ",".join(codes))
        elif mine:
            ls = sorted({f"{v[2]}/{v[3]}" for v in mine})
            cand = ("other_level_sensor", f"{e.elementid}: level/sensor " + ",".join(ls))
        else:
            continue
        if order[cand[0]] < order[best[0]]:
            best = cand
    return best


def explain_day(cfg, day: dt.date, http, out: Path | None = None) -> Counter:
    """Label the Frost `unknown` stations of missing_<D>.csv; write explain_<D>.csv/.txt."""
    out = out or Path(day.strftime(cfg.get("compare", "out", "{root}/compare/%Y/%m")))
    tag = day.strftime("%Y%m%d")
    src = out / f"missing_{tag}.csv"
    with open(src, newline="") as f:
        rows = [r for r in csv.DictReader(f, delimiter=";")
                if r["provider"] == "frost" and r["reason"] == "unknown"]
    url = cfg.get("frost", "url", "https://frost-rc.met.no/api/v1").rstrip("/")
    endpoints = cfg.get("frost", "endpoints", ["ranked", "base"])
    qok = {None if x == -1 else int(x) for x in cfg.get("frost", "qualitycodes", [0, 1, 2, 5, 6, -1])}
    chunk = int(cfg.get("compare", "explain_stations_per_request", 100))

    # requests: per (time span) the union of elements and stations
    plan = []                    # (row, station, needs or None)
    asks = defaultdict(lambda: (set(), set()))
    for r in rows:
        m = NAME.match(r["file"])
        st = station_number(r["sourceId"])
        nl = needs(r["kind"], r["element"], m.group("stamp")) if m and st is not None else None
        plan.append((r, st, nl))
        for n in nl or []:
            els, sts = asks[span(n.times)]
            els.add(n.element.elementid)
            sts.add(st)
    vals, series = defaultdict(list), set()
    nreq = 0
    for when, (els, sts) in sorted(asks.items()):
        sts = sorted(sts)
        for i in range(0, len(sts), chunk):
            for ep in endpoints:
                params = {"incobs": "true", "stationids": ",".join(map(str, sts[i:i + chunk])),
                          "time": when, "elementids": ",".join(sorted(els)), "levels": "all",
                          "sensors": "all", "qualitycodes": "all"}
                resp = http.get(f"{url}/obs/{ep}/get", params=params)
                nreq += 1
                if resp.status_code == 404:
                    continue
                try:
                    reply = resp.json()
                except ValueError:
                    log.warning("explain: Frost v1 %s %s: reply is not JSON", ep, when)
                    continue
                for v in raw_values(reply):
                    vals[v[0]].append(v)
                    series.add((v[0], v[1]))
    result, counts = [], Counter()
    for r, st, nl in plan:
        if nl is None:
            lab, det = "not_checked", ""
        else:
            has = any((st, n.element.elementid) in series for n in nl)
            lab, det = label(nl, vals.get(st, []), has, qok)
        counts[(r["kind"], r["element"], lab)] += 1
        result.append((r["kind"], r["file"], r["element"], r["sourceId"], lab, det))

    tmp = out / f"explain_{tag}.csv.part"
    with open(tmp, "w", newline="") as f:
        w = csv.writer(f, delimiter=";", lineterminator="\n")
        w.writerow(["kind", "file", "element", "sourceId", "label", "detail"])
        w.writerows(result)
    tmp.replace(out / f"explain_{tag}.csv")
    tmp = out / f"explain_{tag}.txt.part"
    tmp.write_text(explain_text(day, counts, result))
    tmp.replace(out / f"explain_{tag}.txt")
    log.info("explain %s: %d station lines, %d Frost v1 requests, %d present (CASE v3 bug?), "
             "results in %s", day, len(result), nreq, sum(c for k, c in counts.items() if k[2] == "present"), out)
    return counts


def explain_text(day: dt.date, counts: Counter, result: list) -> str:
    keys = sorted({(k, e) for k, e, _ in counts})
    short = {"present": "present", "no_location": "noloc", "too_few": "few", "qc_dropped": "qc",
             "other_level_sensor": "lev/sen", "no_value": "noval", "not_in_frost_v1": "nofrost",
             "not_checked": "notchk"}
    head = (f"Frost v1 check of the CASE v2 stations missing in CASE v3 for an unknown reason, {day}\n"
            "present = a good value CASE v3 should have written (bug); noloc = no location in Frost v1; "
            "few = too few values; qc = only dropped quality codes; lev/sen = only another level or "
            "sensor; noval = no value at that time; nofrost = no series in Frost v1; notchk = not asked\n\n")
    cols = f"{'kind':6} {'element':10}" + "".join(f" {short[x]:>8}" for x in LABELS) + "\n"
    lines = [f"{k:6} {e:10}" + "".join(f" {counts[(k, e, x)]:8}" for x in LABELS) + "\n" for k, e in keys]
    # stations per label, most frequent first (the list for the Frost team)
    per = defaultdict(Counter)
    for kind, _f, el, sid, lab, _d in result:
        per[lab][f"{sid} {el}"] += 1
    tail = []
    for lab in LABELS[:-1]:
        if per[lab]:
            items = ", ".join(f"{k} ({n})" for k, n in per[lab].most_common())
            tail.append(f"\n{lab}: {items}\n")
    return head + cols + "".join(lines) + "".join(tail)
