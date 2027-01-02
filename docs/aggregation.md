# Daily values from hourly files (aggregation)

feedcase reproduces CASE v2's `case_realtime_postproc.R` (called by `CASE.py
postprocess06|18|00`): same windows, products, gap filling, arithmetic, rounding
and file format.

Checks on 12 Dec 2026 (2–3 Dec 2025 frost, fmi, smhi; 1 Dec 2026 frost, fmi; R run on
a frozen copy of the CASE v2 hourly files):
- with `frac_rule = "casev2"`: all 77 files **byte-identical** to the R output;
- with `frac_rule = "per_station"` (**default**, decided 12 Dec 2026): the same line
  for every station CASE v2 writes, plus 200 stations that CASE v2 drops because of
  its completeness bug (32 977 instead of 32 777 station values, none missing).

## Windows

| window | hours (UTC, inclusive) | file label |
|---|---|---|
| `06to06` | D−1 07 … D 06 | D |
| `18to18` | D−1 19 … D 18 | D |
| `00to00` | D 01 … D+1 00 | D |

In the configuration a product has `end_hour` = 6, 18 or 0; the window is the 24
hours ending at D `end_hour`:00 (for 0: D+1 00:00). A new window is one more entry.

## Products (as CASE v2, `[aggregate] daily` in the configuration)

| provider | 06to06 | 18to18 | 00to00 |
|---|---|---|---|
| frost_Norway | TA → TAMRR (mean), TAXRR (max), TANRR (min); TA_010 → TAMRR010, TAXRR010, TANRR010; RR_1 → RR (sum); RR_010 → RR010 (sum) | TA → TAX, TAN; TA_010 → TAX010, TAN010 | TA → TAM; TA_010 → TAM010 |
| fmi_Finland | TA → TAMRR, TAXRR, TANRR; RR_1 → RR | TA → TAX, TAN | TA → TAM |
| smhi_Sweden | TA → TAMRR, TAXRR, TANRR; RR_1 → RR | TA → TAX, TAN | TA → TAM |

## Rules (per product and day)

1. Stations: every `sourceId` in at least one of the 24 hourly files, in order of
   first appearance; lon/lat/z from the first file where the station appears.
2. A missing file or a station missing from a file = missing value.
3. RR and RR010 (output element): −1 → 0.
4. Gap filling: a missing hour whose previous and next hours are both valid gets
   their mean (R: `stats::filter(c(.5, 0, .5), sides = 2)`). The first and last hour
   are never filled; filled values are not used to fill other gaps.
5. Completeness, `frac` = 0.9 (22 of 24 values), see below.
6. mean / max / min / sum, rounded to 3 decimals as R's `round(x, 3)`.
7. Stations without a value are not written; no file if no station has a value.

### The completeness rule of CASE v2 (`frac_rule = "casev2"`)

The R script has

```r
if ( length( ix <- which( count < (argv$frac*dim(data_less_gaps)[2])) > 0)) res[ix] <- res0[ix]
```

Because `<-` binds weaker than `>`, `ix` is `which(...) > 0` (all `TRUE`), and R
recycles it over all stations. So:

- if **no** station of the file has fewer than 22 values: each station gets the
  function of its valid values (22, 23 or 24 values; a sum may cover 22–23 hours);
- if **at least one** station has fewer than 22 values: **every** station with a
  gap left after gap filling gets no value (R's `res0`, the function without
  `na.rm`), i.e. only stations with 24 values (after filling) are written.

In practice the second case is the usual one (some station always has a poor day),
so CASE v2 daily values effectively need all 24 hours, single gaps filled.
`frac_rule = "per_station"` applies the intended rule (each station on its own:
≥ 22 values) and is the **default** (decision 12 Dec 2026: same format as CASE v2,
never fewer stations, more where possible). `"casev2"` reproduces the R files exactly
(used for the byte-identity check below).

### Arithmetic

As R on x86-64: `mean` and `sum` accumulate in long double (80 bit) in the file
order; `mean` adds R's correction pass; `round(x, 3)` takes the closer of the two
3-decimal candidates (ties to the even digit). A plain float mean would differ in
the 3rd decimal for values like −5.6625 (seen in the check).

## Command

```bash
uv run feedcase aggregate --config config/case_v3_storeB.toml --from 2026-12-01 [--to 2026-12-03] \
    [--provider frost fmi smhi] [--window 6 18 0] [--path hour01=/other/%Y/%m/%d --path day=...]
```

Output files are written with the merge rule (new values win, stations only in the
existing file are kept).

## Re-checking against CASE v2 on PPI

`case3_agg_reference.sh` (step-0 scripts) froze the CASE v2 hourly files of the test
days in `case3_test/agg_ref/in` and ran the R script into `case3_test/agg_ref/rref`:

```bash
T=/lustre/storeB/project/metkl/senorge2/case/case3_test/agg_ref
cd ~/projects/r8/feedcase
sed 's/frac_rule = "per_station"/frac_rule = "casev2"/' config/case_v3_storeB.toml > $T/casev2.toml
for args in "--from 2025-12-02 --to 2025-12-03" "--from 2026-12-01 --provider frost fmi"; do
  uv run feedcase aggregate --config $T/casev2.toml $args \
    --path "hour01=$T/in/hour01/%Y/%m/%d" --path "day=$T/py/day/%Y/%m/%d" --path "tmp=$T/tmp" > /dev/null
done
diff -r $T/rref/day $T/py/day && echo "identical"
```

## Monthly files

New in CASE v3 (CASE v2 has none; decision B, 12 Dec 2026). `feedcase/monthly.py` makes
them from the CASE v3 daily files, for all three providers and every daily file:

| daily file | monthly file (`raw/month/%Y/`) |
|---|---|
| `{prefix}_{EL}_%Y%m%d.txt` (official daily value) | `{prefix}_{EL}_%Y%m.txt` |
| `{prefix}_{EL}_{HH}to{HH}_%Y%m%d.txt` (window) | `{prefix}_{EL}_{HH}to{HH}_%Y%m.txt` |

- Function from the element name: `RR*` sum, `TAM*` mean (TAM, TAMRR, TAM010, …),
  `TAX*` max, `TAN*` min; other elements are skipped.
- Completeness (`[monthly]`): sums need every day of the month (`frac_sum = 1.0`),
  mean/max/min at least 90 % of the days (`frac = 0.9`; 27 of 30, 28 of 31); no gap
  filling. Precipitation −1 counts as 0.
- Values rounded half up to 1 decimal (`decimals`); coordinates from the first day the
  station appears; files merged and written atomically.
- The `monthly` cycle (01:30 UTC) redoes the previous and the current month every day
  (`[cycle] monthly_months = 2`), so late daily values (up to 14 days, `dailylate`) reach
  the previous month. The current month gets temperature files from day 27–28 on and
  RR files on its last day.
- By hand: `uv run feedcase monthly --config config/case_v3_storeB.toml --from 2026-11 --to 2026-12`
  (`--provider imgw …`: only these providers).
