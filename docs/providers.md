# FMI and SMHI downloads

Both downloads follow CASE v2 (`case_realtime_fmi_opendata_store?.R`,
`case_realtime_smhi_opendata[_dev].R`, gibson). The results are merged into the CASE v3
files with the usual rule (newest value wins, nothing is removed, atomic writes, a
file is rewritten only if something changed).

## FMI (open data WFS, no key)

| CASE element | FMI parameter | stored query |
|---|---|---|
| TA, RR_1, FF, DD, FG, UU, PR | t2m, r_1h, ws_10min, wd_10min, wg_10min, rh, p_sea | `fmi::observations::weather::multipointcoverage` |
| TAM, RR, TAN, TAX (daily) | tday, rrday, tmin, tmax | `fmi::observations::weather::daily::multipointcoverage` |

- Area: bbox `19.09,59.3,31.59,70.13` (as CASE v2).
- Hourly: the query returns 10-minute rows; only minute 00 is kept. At most 24 h per
  request (`max_hours`; FMI allows 168 h, but a 144 h request took 383 s).
- Daily labels (CASE convention, as CASE v2): `tday` (calendar day), `tmin`/`tmax`
  (18 → 18 ending on the stamp day) are written on the stamp day; `rrday` stamped S
  (S 06 → S+1 06) is written as `RR_{S+1}`.
- Precipitation `-1` (no precipitation) is written as 0. FMI gives no quality codes.
- Station id `FMI<fmisid>:fmi`, lon/lat from the reply, z from the CASE v2 station
  list (`/lustre/storeB/project/metkl/senorge2/case/etc/fmi_oper_list_of_stations.html`,
  tab separated, rows without an elevation are ignored as in gibson). Stations not in
  the list get z from the DEM (`meps_gmted2010_1km_topo.nc`, nearest 1 km cell within
  2 km; it smooths peaks, e.g. Saana 778 m instead of 1002 m); CASE v2 writes `NA`.
  `feedcase download` prints the stations missing from the list, so the list can be
  updated by hand (the FMI page is built by JavaScript and cannot be fetched).

Check against CASE v2 with the real FMI replies downloaded on PPI on 2026-12-12
(`tests/data/fmi`):
- hour 2026-12-01T12, 7 elements: byte-identical to CASE v2 (without the DEM); with
  the DEM only z of the 6 stations missing from the list changes (NA → DEM);
- daily files of 2026-12-01 and 12-02: identical lines, same order, plus one
  precipitation station per day that reported after CASE v2's download (FMI101248,
  FMI101947).

## SMHI (metobs open data, no key)

| CASE element | parameter | | CASE element | parameter |
|---|---|---|---|---|
| TA | 1 | | TAM (daily) | 2 |
| DD | 3 | | RR (daily) | 5 |
| FF | 4 | | TAN (daily) | 19 |
| UU | 6 | | TAX (daily) | 20 |
| RR_1 | 7 | | | |
| PR | 9 | | | |
| FG | 21 | | | |

- `--period latest-hour` (hourly only): `parameter/{p}/station-set/all/period/latest-hour`,
  7 requests (CASE v2 production script).
- `--period latest-day` / `latest-months`: the active stations of each parameter from
  `parameter/{p}.json`, then `parameter/{p}/station/{key}/period/<period>/data.json`
  per station (CASE v2 dev script; `station-set/all` has no latest-day). About 1200
  requests for the 7 hourly parameters, 4 in parallel (`parallel`), about 2 minutes.
- `--period corrected-archive` (hourly and daily, needs `--from`, `--to` default now):
  `parameter/{p}/station/{key}/period/corrected-archive/data.csv`, the
  quality-controlled history of each station (CSV, a header block then
  `date;time;value;quality` lines, or `from;to;day;value;quality` for daily values). It
  ends about 3 months before today. Every station whose period reaches `--from` is
  asked, active or closed since. Same quality rule and labels as the JSON values. One
  element at a time; `--elements TA RR_1` and `--stations 98230,188790` restrict it.
- Daily values are new in CASE v3 (CASE v2 has no SMHI daily downloads). Each value
  has `from`/`to`; the CASE label is the date of `to − 1 s`:
  param 2 (D 00 → D+1 00) → `TAM_D`; param 5 (D 06 → D+1 06, ref D) → `RR_{D+1}`;
  params 19/20 (D−1 18 → D 18) → `TAN_D`/`TAX_D`. This is the same convention as
  FMI and Frost v1 in CASE v3.
- Quality codes kept: G, Y and missing (as CASE v2); R is dropped.
- Station id `SMHI<key>`, lon/lat/z from the station listing (`height` there is the
  station elevation; in the per-station `data.json` the `station.height` field is the
  sensor height above ground and is not used).
- Hourly values not at minute 00 are ignored.

Tests use the real replies downloaded on PPI on 2026-12-12 (`tests/data/smhi`); the
corrected-archive CSV in the tests is written after the SMHI format (checked on PPI with
one station before the fill).

### SMHI 2026 fill (once, December 2026)

CASE v2 has SMHI 2026 files only from 4 Aug 2026 (copied from the workstation). CASE v3
fills the whole year, in this order (later steps win where they overlap):
1. hourly and daily `corrected-archive` from 2026-01-01 to the end of the archive
   (about 1 Sep 2026);
2. hourly and daily `latest-months` (about the last 4 months): where it overlaps the
   archive (August) the values are the ones CASE v2 got, since CASE v2 used
   latest-day/latest-months;
3. `feedcase aggregate --provider smhi` for every day of 2026, then `feedcase monthly`.
The steps are in the step-0 script `case3_smhi_fill.sh` (logs on Lustre); a run for one
station into a test root comes first.
