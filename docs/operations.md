# Operations: cycles, cron, SGE, locks, logs

One cron line → one SGE job (`sge/feedcase_cycle.sh`) → one cycle
(`feedcase cycle <name> --config ...`). CASE v2 starts ~41 jobs per hour; CASE v3 about 5.

| cycle | cron (UTC) | Frost v1 | FMI | SMHI | DMI | then |
|---|---|---|---|---|---|---|
| `hourly` | :04 :19 :34 :49 | hours H−2…H, one instant request per hour | hours H−2…H | latest-hour | hours H−2…H, one request per element | daily window files of the days touched |
| `catchup` | 00:40 06:40 12:40 18:40 | the last 72 h, one 24-h interval request per day | the last 72 h | latest-day per active station, 00:40 run only | the last 72 h, one request per element | daily window files of the days touched |
| `daily` | :25 at 06–12 and 18–20 (as CASE v2) | daily values D−2…D | daily D−3…D | official daily, latest-day (07, 12, 20 UTC runs only) | TAN/TAX D−2…D (12-h extremes) | — |
| `dailylate` | 00:25 | daily values D−14…D−1 | daily D−14…D−1 | official daily, latest-months | TAN/TAX D−14…D−1 | CASE v2 comparison of D−2 and D−7 ([docs/compare.md](compare.md)); old logs deleted |
| `monthly` | 01:30 | — | — | — | — | monthly files of the previous and the current month, from the daily files ([docs/aggregation.md](aggregation.md#monthly-files)) |

DMI runs when `dmi` is listed in `[providers]` (remove the line to switch it off).
H = current hour, D = today (UTC). Spans and hours are in `[cycle]` of the config.

SMHI (decided 12 Dec 2026): the routine is `station-set/all/period/latest-hour`
(7 requests) in every hourly run; the per-station `latest-day` requests (~1200, about
22 s) run once a day for catch-up and gap filling (`smhi_catchup_hours = [0]`). About
2 500 SMHI requests per day in all (with the official daily values).
Expected run times (12–13 Dec 2026): hourly 4–5.5 min, catchup 8–9 min, daily 3–4 min, dailylate ~18 min.

- **Failures**: a provider that fails is logged with its traceback; the others still
  run; the job exits with 1. HTTP retries: timeouts, refused or dropped connections (also a reply cut off
  half-way, "Response ended prematurely", seen from Frost v1 on 14 Dec 2026), 429 and
  5xx up to `retries` (5)
  with Retry-After or the backoff; 401 once (`auth_retries`), since Frost v1 answered
  one 401 in the middle of a run on 14 Dec 2026 with valid credentials.
- **Order**: FMI, SMHI, DMI (and PWS) run before Frost, so a slow Frost cannot stop them
  (2 January 2027: three `daily` jobs and one `catchup` hung on Frost until SGE killed them).
- **Locks**: `case_real_v3/run/cycle_hourly.lock` (hourly + catchup) and
  `cycle_daily.lock` (daily + dailylate) and `cycle_monthly.lock` (monthly), so two jobs never merge into the same files
  at once. A cycle whose lock is held logs "skipped" and stops (the next run or the
  catch-up covers it). The `catchup` first waits up to 20 minutes (`lock_wait_minutes`):
  on 1 January 2027 slow Frost runs held the lock at :40 and the catch-up was skipped. A lock older than `lock_stale_minutes` (75; SGE kills jobs at
  1 h) is removed.
- **Logs**: one file per job, `case_real_v3/log/%Y/%m/<start>_<cycle>.log`; one line
  per job in `case_real_v3/log/summary_%Y%m.txt` (per provider and step: status,
  requests, retries, files, station lines, seconds); SGE output in
  `case_real_v3/log/sge`. Files older than `log_keep_days` (90) are deleted by
  `dailylate`.
- **Alerts**: a watched provider/element (TA, UU, PR, FF, DD, RR_1) with 0 stations in
  `alert_runs` (3) hourly runs in a row → one line in
  `case_real_v3/log/ALERT_%Y%m%d.txt` (and an ERROR in the job log).
- **SGE**: same options as CASE v2's `case2.sh` (`operational-r8.q`, project
  NVE-Flom, 5 GB, 1 h); one Frost catch-up day needs ~1.1 GB. `TMPDIR` is
  `case_real_v3/run/tmp` (never /tmp); `uv run --frozen` (never resolves or downloads
  packages in a cron run).

## Start on PPI (storeB)

```bash
cd ~/projects/r8/feedcase
mkdir -p /lustre/storeB/project/metkl/senorge2/case/case_real_v3/log/sge
date -u; date                    # cron times are local: check that PPI runs on UTC
# one manual run of each cycle on a compute node:
qsub -o /lustre/storeB/project/metkl/senorge2/case/case_real_v3/log/sge -j y sge/feedcase_cycle.sh hourly
# ... then add sge/crontab_case_v3.txt to klimatop's crontab, next to the CASE v2 block
```

A repair for a past time: `uv run feedcase cycle catchup --config ... --now 2026-12-10T12`
(the cycle runs as if it were that hour). For longer gaps use `feedcase download`.

storeA: copy the config to `config/case_v3_storeA.toml` (change `root`), and the cron
block with `v3cfg`/`v3sge` pointing to storeA.
