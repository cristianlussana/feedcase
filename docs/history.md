# History in CASE v3

CASE v3 writes its own files from 11 Dec 2026 (SMHI: all of 2026, from the archive). For
earlier dates (decided 15 Dec 2026):

| layer | what | how |
|---|---|---|
| 1 | CASE v2 Frost/FMI/SMHI files: `day` from 1957 (Frost) / 1959 (FMI), `hour01` from 2011 (Frost) / 2022 (FMI, SMHI); window files copied too | `feedcase copyv2` |
| 2 | SMHI before 2026 from `corrected-archive` (official daily TAM/RR/TAN/TAX, hourly) | `feedcase download --provider smhi --period corrected-archive` (later) |
| 3 | FMI hourly before 2022, Frost re-downloads | later, per period, after label checks |
| 4 | ECA&D before 1957 (from 1850) | `feedcase ecad build --from 1850-01-01 --to 1956-12-31`, then install |

CASE v2 content of the old years (from `ls`, 15 Dec 2026): day files 1957–2010 Frost RR,
TAMRR, TAM, TAN, TAX and FMI RR, TAM, TAN, TAX (9 files per day); window files from
about 2011–2015; hourly Frost DD, FF, PR, RR_1, TA, UU from 2011; 2022: ~186 000 hourly files.

## `feedcase copyv2`
Copies every CASE v2 file of frost_Norway / fmi_Finland / smhi_Sweden of each day and
kind (`hour01`, `day`) to the same CASE v3 folder **only if CASE v3 has no file of that
name** (CASE v3's own files are never replaced; ecad_* and other files are not copied).
CASE v2 is only read. Plain read/write copy to `<name>.part` (no sendfile: a fast kernel
copy came out short on Lustre once, 16 Dec 2026), byte check against the original,
rename; modification time kept. A file that fails twice is skipped and listed in
`failed.txt`; the run goes on. A rerun skips what is already copied.
The names copied go to `case_real_v3/copyv2/<run>/copied_<YYYY>.txt` (provenance), with
`summary.json`. Long periods as an SGE job:
```bash
L=/lustre/storeB/project/metkl/senorge2/case/case_real_v3/log/sge
uv run --frozen feedcase copyv2 --config config/case_v3_storeB.toml --from 1957-01-01 --to 2026-12-14 --dry-run
qsub -o $L/copyv2.log sge/feedcase_run.sh copyv2 --from 1957-01-01 --to 2026-12-14
```
