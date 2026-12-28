# PWS stream (private weather stations)

`pws_Nordic` daily files from the MET Nordic hourly station files. Code `feedcase/pws.py`,
config `[pws]`, design doc `case_v3_pws_design.md` (project data_download, 28 Dec 2026).

## Input
Hourly station files (hour-ending UTC; `lat;lon;elev;value;prid;dqc`), first existing file per hour:
- TA: `yr_short/%Y/%m/%d/obs_ta_*` (from 2018), then `klinogrid/archive/met_nordic_analysis/v3_work` (2012-09 … 2023).
- RR_1: `yr_short/…/obs_rr1_*`, then `…/v4_work`.

Providers (prid): 3 Netatmo, 5 SVV, 6 Bergen, 8 Luftambulanse, 9 Holfuy, 10 Cordulus. Not used:
1 WMO, 2 non-WMO, 4 foreign, 7 FMI (in Frost/FMI/SMHI/DMI already), 100 radar. Only `dqc == 0`.

## Stations
- Station = prid + position rounded to 5 decimals, and the elevation must not change inside a
  day window (else the station is left out that day). Id `PWS<key>:<prid>`,
  key = (lat×1e5 + 9e6)×1e10 + (lon×1e5 + 1.8e7)×100 + prid.
- Cordulus (`cluster_m`, 50 m): positions within 50 m with the same elevation are one station;
  id = first position of the window, lon/lat written = mean position (ids may change between days).
- Same station twice in one hourly file: that station-hour is left out.
- z = `elev`; DEM (`[dem]`) where `elev` is NA.

## Daily files (window files, as the other providers' computed files)
| file | from | window |
|---|---|---|
| `RR_06to06` | RR_1, sum/n × 24 | 07 D−1 … 06 D |
| `TAMRR_06to06`, `TAXRR_06to06`, `TANRR_06to06` | TA mean / max / min | 07 D−1 … 06 D |
| `TAX_18to18`, `TAN_18to18` | TA max / min | 19 D−1 … 18 D |
| `TAM_00to00` | TA mean | 01 D … 00 D+1 |

- Only hours whose file exists count (file-hours); a window needs ≥ 70 % (17 of 24), else no file.
- Single missing hours are filled per station with Theil–Sen (2 obs before, 1–2 after; at the window
  edges the hours just outside are used, else extrapolation from the first/last 3 obs; RR 0 when both
  neighbours are 0, never negative). Two or more missing hours in a row: not filled.
- A station needs observed + filled ≥ ceil(0.95 × file-hours) for TA, ≥ ceil(0.98 × file-hours) for RR.
- Mean = sum/n; RR = sum/n × 24; **TAN/TAX = min/max of the observed hourly values** (instant values
  at full hours, so less extreme than sensor extremes; filled hours not used).
- Monthly files from these daily files, as for every provider (`feedcase monthly`).

## Running
- Daily cycle at 07 and 19 UTC (`pws_daily_hours`): days D−2 … D; dailylate: D−4 … D−1. Local files only.
- History: `qsub -o $L/pws_2018.log sge/feedcase_run.sh pws --from 2018-01-01 --to 2018-12-31`
  (~30–60 s per day with ~66 000 Netatmo stations). Netatmo: a few hundred stations in 2013, ~2 000 in
  2014, none 2014-10 … 2016-11, ~14 000 in 2017, ~66 000 in 2026.
