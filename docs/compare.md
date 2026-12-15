# CASE v2 / CASE v3 comparison

`feedcase compare --config ... --from D [--to D2]` (and every night in the `dailylate`
cycle, for 2 and 7 days ago: at 00:25 CASE v2 has not yet downloaded the last hours of
yesterday again, e.g. RR_1 at 23 UTC) compares every station file with the same name in
`case_real_v2/raw/{hour01,day}/D` and `case_real_v3/raw/{hour01,day}/D`. CASE v2 is only
read; only the providers CASE v3 makes are compared (`frost_Norway`, `fmi_Finland`,
`smhi_Sweden`; `ecad_*` and other CASE v2 files are skipped). A CASE v2 file that cannot
be read is logged and skipped. Results go to `case_real_v3/compare/%Y/%m/` (CSV with `;`
and plain `\n` line ends):

| file | content |
|---|---|
| `compare_D.txt` | summary per provider, kind (hour01/day) and element |
| `compare_D.csv` | one row per file: stations in both / only CASE v2 / only CASE v3, values that differ, max \|diff\|, coordinate or z differences |
| `missing_D.csv` | every CASE v2 station missing in CASE v3, with a reason |
| `values_D.csv` | the largest value differences per file (`max_values`, default 20) |

Reasons for a missing CASE v2 station:
- `sefi_in_frost`: Swedish/Finnish station in a CASE v2 Frost file. Frost v1 has no
  SE/FI observations; CASE v3 has them in the FMI/SMHI files.
- `known_frost`: on `[compare.known_missing]`, the Norwegian stations Frost v1 does not
  give, **one list per element** (`TA = [...]`, `TA_010 = [...]`, …; key `all` = every
  element; a plain list `known_missing = [...]` still means every element). A station is
  listed only for the elements it lacks, so a station without TA_010 still shows up as
  `unknown` if it loses TA. The lists of 13 Dec 2026 come from the 12 Dec comparison: in
  CASE v2 that day, in no CASE v3 file of 11–13 Dec, and `--explain` found no Frost v1
  value (script `case3_known_missing.py`). Report them to the Frost team.
- `file_missing_v3`: the CASE v3 file does not exist.
- `unknown`: to look at (new stations missing from Frost v1, or a CASE v3 problem).

Expected differences (not errors), from the checks of 1, 11 and 12 Dec 2026:
- coordinates with 6 decimals in Frost v1 (7 in CASE v2), FMI z from the DEM where
  CASE v2 has `NA`;
- Frost hourly values that Frost changed after CASE v2's single download (CASE v3
  re-downloads hours for 3 days);
- Frost TAM: Frost v1's daily mean differs from Frost v0's by ±0.1 °C at 13–22 % of the
  stations;
- Frost stations where Frost v1 has a different series than Frost v0 (e.g. SN46432 TA
  −4.6 vs −14.6, SN49085, SN77295 on 12 Dec 2026): report to the Frost team.
- more stations and more files in CASE v3 (`only_v3`, CASE v3-only files).

## Why is a Frost station `unknown`? (`--explain`)

`feedcase compare --config ... --from D --explain` also asks Frost v1 about each Frost
station of `missing_D.csv` with reason `unknown`. For that station only, and for the
element and time(s) CASE v3 uses for the file, it asks `ranked` and `base` with all
levels, sensors and quality codes (one request per time span and up to
`explain_stations_per_request` stations, default 100). Labels, in `explain_D.csv`
(one row per station and file, with a detail) and `explain_D.txt` (counts per element,
then the stations per label, most frequent first):

| label | meaning |
|---|---|
| `present` | a good value at sensor 0 and the standard level: CASE v3 should have written it — **a bug to look at** |
| `no_location` | a good value, but Frost v1 has no station location for that time |
| `too_few` | good values, but fewer than CASE v3 needs (RR_010 5 of 6, TAX/TAN 2 twelve-hour values or 130 ten-minute extremes) |
| `qc_dropped` | values only with quality codes CASE v3 drops (detail: the codes) |
| `other_level_sensor` | values only at another level or sensor (detail: level/sensor) |
| `no_value` | the series exists, but has no value at the time(s) needed |
| `not_in_frost_v1` | no series of that element for the station |
| `not_checked` | not asked: TAMRR (comes from the hourly TA files), window files |

`--explain` is off by default (it costs requests); it is meant for a few days at a time.
Stations that stay `not_in_frost_v1` go to `[compare] known_missing` and the Frost team
report; `present` means a CASE v3 fix.

FMI and SMHI files must be identical apart from the z above and late values: any
`val_diff` there is worth a look.
