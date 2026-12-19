from __future__ import annotations

import csv
import datetime as dt
import re
from pathlib import Path
from typing import Any

HOUR_VARS = ["TA", "RR_1", "UU", "PR", "FF", "DD", "FG", "TA_010"]
DAY_VARS = ["RR", "TAM", "TAMRR", "TAN", "TAX"]
DAY_AGGS = ["", "00to00_", "06to06_", "18to18_"]

SUMMARY_RE = re.compile(
    r"^(?P<start>\S+)\s+(?P<end>\S+)\s+(?P<cycle>\S+)\s+rc=(?P<rc>\d+)\s*(?P<rest>.*)$"
)
STEP_RE = re.compile(
    r"(?P<prov>[a-z]+)\[(?P<what>[^\]]+)\]=(?P<status>ok|FAIL)/req(?P<req>\d+)/retry(?P<retry>\d+)"
)


def count_stations(path: Path) -> int | None:
    """Return data row count (lines minus header), or None if file missing."""
    if not path.is_file():
        return None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            lines = sum(1 for _ in f)
        return max(0, lines - 1)
    except OSError:
        return None


def collect_hourly_counts(
    v3_raw: Path,
    v2_raw: Path | None,
    providers: list[str],
    window_days: int,
    now_utc: dt.datetime,
) -> list[dict[str, Any]]:
    end = now_utc.replace(minute=0, second=0, microsecond=0)
    start = end - dt.timedelta(days=window_days)
    rows: list[dict[str, Any]] = []
    cur = start
    while cur <= end:
        sub = cur.strftime("%Y/%m/%d")
        stamp = cur.strftime("%Y%m%d%H")
        for prov in providers:
            for var in HOUR_VARS:
                fname = f"{prov}_{var}_{stamp}.txt"
                n_v3 = count_stations(v3_raw / "hour01" / sub / fname)
                n_v2 = count_stations(v2_raw / "hour01" / sub / fname) if v2_raw else None
                rows.append({
                    "time": cur.strftime("%Y-%m-%dT%H:00Z"),
                    "provider": prov,
                    "var": var,
                    "n_v3": n_v3 if n_v3 is not None else -1,
                    "n_v2": n_v2 if n_v2 is not None else -1,
                })
        cur += dt.timedelta(hours=1)
    return rows


def collect_daily_counts(
    v3_raw: Path,
    v2_raw: Path | None,
    providers: list[str],
    window_days: int,
    today_utc: dt.date,
) -> list[dict[str, Any]]:
    start = today_utc - dt.timedelta(days=window_days)
    rows: list[dict[str, Any]] = []
    cur = start
    while cur <= today_utc:
        sub = cur.strftime("%Y/%m/%d")
        stamp = cur.strftime("%Y%m%d")
        for prov in providers:
            for var in DAY_VARS:
                for agg in DAY_AGGS:
                    fname = f"{prov}_{var}_{agg}{stamp}.txt"
                    n_v3 = count_stations(v3_raw / "day" / sub / fname)
                    n_v2 = count_stations(v2_raw / "day" / sub / fname) if v2_raw else None
                    rows.append({
                        "date": cur.strftime("%Y-%m-%d"),
                        "provider": prov,
                        "var": var,
                        "agg": agg.rstrip("_") or "official",
                        "n_v3": n_v3 if n_v3 is not None else -1,
                        "n_v2": n_v2 if n_v2 is not None else -1,
                    })
        cur += dt.timedelta(days=1)
    return rows


def parse_summary_logs(
    log_dir: Path, days: int = 2, now_utc: dt.datetime | None = None
) -> list[dict[str, Any]]:
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    cutoff = (now - dt.timedelta(days=days)).strftime("%Y-%m-%d")
    months = {now.strftime("%Y%m"), (now - dt.timedelta(days=days)).strftime("%Y%m")}
    records: list[dict[str, Any]] = []
    for ym in sorted(months):
        p = log_dir / f"summary_{ym}.txt"
        if not p.is_file():
            continue
        with p.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                m = SUMMARY_RE.match(line.strip())
                if not m or m.group("start")[:10] < cutoff:
                    continue
                retries = sum(int(sm.group("retry")) for sm in STEP_RE.finditer(m.group("rest")))
                fails = sum(
                    1 for sm in STEP_RE.finditer(m.group("rest")) if sm.group("status") == "FAIL"
                )
                records.append({
                    "start": m.group("start"),
                    "end": m.group("end"),
                    "cycle": m.group("cycle"),
                    "rc": int(m.group("rc")),
                    "retries": retries,
                    "fails": fails,
                })
    return records


def save_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)
