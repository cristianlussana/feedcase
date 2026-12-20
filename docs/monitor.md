# feedcase monitor

`feedcase monitor --config config/case_v3_storeB.toml` (cron every 2 h at :12 through
`sge/feedcase_monitor.sh`) reads CASE v3 (and CASE v2) files, the summary lines, ALERT files and the
nightly comparison, and writes figures plus `index.html` to `[monitor] out_dir`
(`/lustre/storeB/project/metkl/senorge2/lab/case3_monitor/index.html`). It never writes into
`raw/` or CASE v2.

## Tables (`[monitor] cache_dir`, default `{root}/monitor`)
| file | rows |
|---|---|
| `hour01_YYYYMM.csv` | `time;provider;element;n_v3;n_v2` stations per hourly file |
| `day_YYYYMM.csv` | `date;provider;element;window;n_v3;n_v2` stations per daily file (window '' = official) |
| `fresh_YYYYMM.csv` | `run;provider;element;newest;lag_h` newest hourly file at each monitor run |

Empty cell = no file; 0 = empty file. Files younger than `recount_hours` (72) are counted at every
run, older ones only once. Delete the folder to rebuild everything (first run takes longer).

## Page
- **Status**: per provider ok / warning / critical. Critical: newest TA file > 6 h old, TA stations
  < 50 % of the 30-day median of that hour, no ok hourly step for 3 h, ALERT lines. Warning: newest TA
  > 3 h old, TA < 80 % of the median, failed steps in the last 24 h.
- **Heatmaps** per provider (hourly 7 days, daily 60 days): stations / 30-day median (hourly: same hour
  of day); dark = no file; right column = newest count.
- **CASE v2 comparison**: stations per file in both systems; nightly `compare_*.txt` numbers (unknown,
  val_diff, only_v3) for 60 days.
- **Jobs and freshness**: job durations (× = rc ≠ 0), jobs per day vs 112, retries and failed steps per
  provider; age of the newest TA / RR_1 file.
- **Maps** (lon/lat, no coastline): TA stations v3 vs v2 (hour now−3), daily RR v3 vs v2 (yesterday),
  TA values, daily RR values (DMI: 06to06), share of hours with a value in 7 days for TA and RR_1.

Settings: `[monitor]` in the config (windows, baseline days, expected jobs, providers).
