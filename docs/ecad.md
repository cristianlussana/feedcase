# ECA&D day files (`feedcase ecad`)

Port of `case_ecad_archive_by_date.R` (CASE v2, run by hand as senorge2). By hand, never
in cron; one run at a time (`case_real_v3/run/cycle_ecad.lock`). Design and the NGCD
conventions: project doc `case_v3_ecad_ngcd_design.md`.

## Input
An ECA&D folder (`[ecad] source`, default `ECA/ECA_latest`, a link you update by hand) with
one sub-folder per element `TG TX TN RR` (unpacked `ECA_nonblend_<el>.zip`): `sources.txt`,
`elements.txt`, `date_timestamp.txt`, `<EL>_SOUID<souid>.txt`. The release is the
"File created on" date of `date_timestamp.txt` (e.g. 20260812).

## Output (same names and format as CASE v2)
Per day D (the ECA&D date), in `raw/day/%Y/%m/%d`:
- `ecad_<group>_<EL>_YYYYMMDD.txt`: every source of the group with a value (header only
  if none);
- `ecad_<group>_<ELEID>_YYYYMMDD.txt`: one file per ELEID, only with values (checks and
  diagnostics).

Groups (`[ecad] groups`): Norway (NO), Sweden (SE), Finland (FI), others (every other
country), all inside `box` = lon 3–35, lat 54–72. More groups (Denmark, Baltic states, …)
are config entries. Values: quality flag 0 only, × 0.1, 2 decimals; lon/lat 6 decimals
from d:m:s; z integer; lines in the order of `sources.txt`.

## Steps
```bash
C=config/case_v3_storeB.toml
uv run --frozen feedcase ecad build   --config $C --from 2020-01-01 --to 2026-07-31      # -> ecad/staging/<release>
uv run --frozen feedcase ecad compare --config $C --release 20260812 \
     --ref /lustre/storeB/project/metkl/senorge2/case/case_real_v2/raw/day --from 2020-01-01 --to 2026-07-31
uv run --frozen feedcase ecad install --config $C --release 20260812 --dry-run          # counts only
uv run --frozen feedcase ecad install --config $C --release 20260812
```
- **build** writes only into `[ecad] staging/<release>` (a rebuild of the same dates
  replaces the staged files), plus `manifest.json` (sources per group, ELEIDs, values,
  files).
- **compare** compares the staged files with the `ecad_*` files of any day tree (read
  only): identical, different (lines added/removed/changed), only on one side. Report in
  `[ecad] reports`. Exit code 2 if anything differs.
- **install** moves the staged files of the builds not installed yet (marked in
  `manifest.json`) into `raw/day`; a date without staged files is left alone: a file that exists with other content
  is copied to `[ecad] backup/<release>` first; an installed `ecad_*` file of a staged date
  and element that the release no longer has is moved to the backup. Unchanged files are
  left as they are. Other files (frost, fmi, smhi) are never touched.
- Nothing is ever written under `[compare] v2_root` (CASE v2): the configured ECA&D paths
  and the day folders are checked.

## Long runs: SGE
For long periods run the steps as SGE jobs (`sge/feedcase_ecad.sh`, research-r8.q, 72 h,
8 GB; the log ends with `exit <code>`):
```bash
L=/lustre/storeB/project/metkl/senorge2/case/case_real_v3/log/sge
qsub -o $L/ecad_build.log   sge/feedcase_ecad.sh build --from 1957-01-01 --to 2026-07-31
qsub -o $L/ecad_compare.log sge/feedcase_ecad.sh compare --release 20260812 \
     --ref /lustre/storeB/project/metkl/senorge2/case/case_real_v2/raw/day --from 1957-01-01 --to 2026-07-31
qsub -o $L/ecad_install.log sge/feedcase_ecad.sh install --release 20260812
```
`qstat` shows the job; one ECA&D run at a time (lock `run/cycle_ecad.lock`, a second job
stops at once). Times on PPI for 1957–2026: build ~2 h, compare ~11 h.

## ELEID guard
`[ecad.eleids]` lists every ELEID with its description from `elements.txt`. A build stops
if a source of the box uses an ELEID that is not listed or whose description changed;
check it, add it to the config, or run with `--accept-new` (warnings only).
