from __future__ import annotations

import datetime as dt
import tomllib
from pathlib import Path

from .collect import (
    collect_daily_counts,
    collect_hourly_counts,
    parse_summary_logs,
    save_csv,
)
from .plots import (
    plot_health_overview,
    plot_provider_daily,
    plot_provider_hourly,
)


def run_monitor(config_path: Path) -> list[Path]:
    with config_path.open("rb") as f:
        cfg = tomllib.load(f)

    mon = cfg["monitor"]
    v3_root = Path(cfg["paths"]["root"])
    v3_raw = v3_root / "raw"
    v2_raw = (
        Path("/lustre/storeB/project/metkl/senorge2/case/case_real_v2/raw")
        if mon.get("compare_v2", True)
        else None
    )
    if v2_raw and not v2_raw.exists():
        v2_raw = None

    out_dir = Path(mon["out_dir"])
    staging_dir = Path(mon["staging_dir"])
    cache_dir = Path(mon["cache_dir"])
    providers = mon.get("providers", ["frost_Norway", "fmi_Finland", "smhi_Sweden", "dmi_Denmark"])

    now_utc = dt.datetime.now(dt.timezone.utc)
    hourly_rows = collect_hourly_counts(
        v3_raw, v2_raw, providers, int(mon.get("hourly_window_days", 7)), now_utc
    )
    daily_rows = collect_daily_counts(
        v3_raw, v2_raw, providers, int(mon.get("daily_window_days", 30)), now_utc.date()
    )
    save_csv(cache_dir / "counts_hour01.csv", hourly_rows)
    save_csv(cache_dir / "counts_day.csv", daily_rows)

    summary_records = parse_summary_logs(v3_root / "log", days=2, now_utc=now_utc)
    alerts = sorted(p.name for p in (v3_root / "log").glob("ALERT_*.txt"))

    written = [plot_health_overview(summary_records, alerts, staging_dir, out_dir, now_utc)]
    for prov in providers:
        written.append(plot_provider_hourly(hourly_rows, prov, staging_dir, out_dir))
        written.append(plot_provider_daily(daily_rows, prov, staging_dir, out_dir))
    return written


def main(argv: list[str] | None = None) -> int:
    import sys
    args = argv if argv is not None else sys.argv[1:]
    cfg = Path(args[0]) if args else Path("config/case_v3_storeB.toml")
    for p in run_monitor(cfg):
        print(f"wrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
