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
  < 50 % of the 30-day median of that hour, no ok hourly step for 3 h, ALERT lines of the last 3 h.
  Warning: newest TA > 3 h old, TA < 80 % of the median, failed steps in the last 24 h, ALERT lines
  3 to 24 h old (older ones are not shown).
- **Status of the cycles** (tile "cycles"; hourly, catchup, daily, dailylate, monthly). Warning: no
  completed run for longer than `cycle_max_age_h` (a run skipped because of the lock does not count),
  or a job killed in the last 24 h: it has a job log but, 65 minutes after its start, no summary line
  (2 January 2027: `daily` and `catchup` hung on Frost until SGE killed them, and no summary line said so).
- **Heatmaps** per provider (hourly 7 days, daily 60 days): stations / 30-day median (hourly: same hour
  of day); dark = no file; right column = newest count.
- **CASE v2 comparison**: stations per file in both systems; nightly `compare_*.txt` numbers (unknown,
  val_diff, only_v3) for 60 days.
- **Jobs and freshness**: job durations (× = rc ≠ 0), jobs per day vs 112, retries and failed steps per
  provider; age of the newest TA / RR_1 file.
- **Elevation and fylker**: stations per elevation band (0–100, 100–300, 300–500, 500–800, 800–1200,
  >1200 m; `elevation_bands`) for TA, RR_1 (hour now−3) and daily RR (yesterday), CASE v3 vs CASE v2,
  and the share per band next to the share of land area from the DEM (`[dem] file`; cached in
  `hypsometry.csv`, delete it to recompute); Norway (stations inside a fylke) and all providers.
  Stations per fylke (2024 fylker, `fylker_shp`) and a fylke map of TA stations per 1000 km².
- **Maps** (cartopy, Lambert; coastlines/borders/lakes from the local Natural Earth copy
  `naturalearth_dir`, never downloaded by the monitor; without it the maps have no background): TA stations v3 vs v2 (hour now−3), daily RR v3 vs v2 (yesterday),
  TA values, daily RR values (DMI: 06to06), share of hours with a value in 7 days for TA and RR_1.

Settings: `[monitor]` in the config (windows, baseline days, expected jobs, providers).

## PWS section (separate)
PWS (`pws_Nordic`) is never mixed into the figures above (status, heatmaps, jobs and maps show
Frost/FMI/SMHI/DMI only; pws job steps are left out of `jobs.png`). Its own section at the end of
the page has a status line (critical: no ok pws step for 15 h or newest TAM_00to00 older than 2
days; warning: TAM < 80 % of the 30-day median or a failed pws step in 24 h) and the figures
`pws_daily.png` (stations per daily file, 60 days, per provider on a log scale), `pws_history.png`
(per monthly file since 2012), `pws_map_prid.png`, `pws_map_TAM.png`, `pws_map_RR.png` (newest
complete day), `pws_elevation.png`, `pws_fylker.png`, `pws_map_fylke.png`. Tables:
`pws_day_YYYYMM.csv` (date;element;prid;n; last `pws_recount_days` = 8 days recounted) and
`pws_month.csv` (from the monthly files). The page is pure ASCII (`&middot;`).

## Europe section (separate)
The European streams (`[eu]` table) are not in the main figures; their own section has a status
table per stream (same rules as the main status), `eu_heat_hourly_<p>.png`, `eu_heat_daily_<p>.png`,
`eu_jobs.png` (eu cycles only, expected `eu_expected_jobs` = 50 per day), `eu_freshness_TA.png`,
`eu_map_streams.png` and `eu_map_TA.png` (12 UTC of yesterday, an hour every stream has since the
countries run once a night; extent from the stations); `eu_map_RR.png`: daily RR of yesterday on the CASE window 06→06 (end day) for every European
stream: its `RR_06to06` file from hourly RR_1, for DWD its official daily file (same period, more
stations); the UK 09→09 files are not used; the status table gives the station count per stream;
`eu_map_density_TA.png` and
`eu_map_density_RR_1.png`: stations per 1000 km² per country (European streams by the country of the
stream; the Nordic countries for comparison, point in country, shared stations counted once, dashed
outline), with the tables `eu_density_TA.csv` and `eu_density_RR_1.csv` (areas in ETRS89-LAEA). Tables `eu_hour01_*`, `eu_day_*`,
`eu_fresh_*` in the cache folder. `jobs.png` shows the main streams and cycles only.
