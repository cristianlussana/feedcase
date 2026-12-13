# CASE v2 / CASE v3 comparison

`feedcase compare --config ... --from D [--to D2]` (and every night in the `dailylate`
cycle, for yesterday and 7 days ago) compares every station file with the same name in
`case_real_v2/raw/{hour01,day}/D` and `case_real_v3/raw/{hour01,day}/D`. CASE v2 is only
read; results go to `case_real_v3/compare/%Y/%m/`:

| file | content |
|---|---|
| `compare_D.txt` | summary per provider, kind (hour01/day) and element |
| `compare_D.csv` | one row per file: stations in both / only CASE v2 / only CASE v3, values that differ, max \|diff\|, coordinate or z differences |
| `missing_D.csv` | every CASE v2 station missing in CASE v3, with a reason |
| `values_D.csv` | the largest value differences per file (`max_values`, default 20) |

Reasons for a missing CASE v2 station:
- `sefi_in_frost`: Swedish/Finnish station in a CASE v2 Frost file. Frost v1 has no
  SE/FI observations; CASE v3 has them in the FMI/SMHI files.
- `known_frost`: on `[compare] known_missing`, the Norwegian stations Frost v1 does not
  have at all (found in December 2026; report to the Frost team).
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

FMI and SMHI files must be identical apart from the z above and late values: any
`val_diff` there is worth a look.
