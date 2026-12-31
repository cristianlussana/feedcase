# European streams: closed periods in zip files (31 Dec 2026)

Why: one text file per element and hour is ~520 000 files per year for `eu/`, and on 31 Dec 2026 `eu/` already had
2.77 million files (Germany hourly alone 1.85 million). Only `eu/` is packed; the Nordic files in `raw/` stay as they are.

| files | zip | packed from |
|---|---|---|
| `eu/<nation>/raw/hour01/%Y/%m/%d/*.txt` | `raw/hour01/%Y/<nation>_hour01_%Y%m.zip` | the 10th of the next month |
| `eu/<nation>/raw/day/%Y/%m/%d/*.txt` | `raw/day/<nation>_day_%Y.zip` | 10 February |
| `eu/<nation>/raw/month` | not packed | |

feedcase writes no 10-minute files (checked 31 Dec 2026: the sources' 10-minute and 1-minute values are used in memory).
If a folder like `raw/min10/%Y/%m/%d` ever appears, eu-pack treats it like `hour01`.

- A member is the original file, byte for byte; `unzip` in `raw/hour01` or `raw/day` restores the tree.
- **Every reader of feedcase finds a file loose or packed** (`feedcase/storage.py`): aggregation, monthly files, monitor,
  merging. The loose file wins. A new download of a packed hour is merged with the packed stations and written as a complete
  loose file; the next eu-pack puts it into the zip.
- **The loose files are kept.** Removing them needs `[eu_pack] allow_remove = true` and `--remove-loose`; only files
  with the same bytes in the zip are removed, under the lock of the eu (Italy: it) cycles.

```bash
C="--config config/case_v3_storeB.toml"
uv run --frozen feedcase eu-pack $C --dry-run                       # what would be packed
qsub -N eu_pack -o $L/eu_pack.log sge/feedcase_run.sh eu-pack       # every closed period not packed yet
uv run --frozen feedcase eu-pack $C --nation latvia --check         # loose files against the zips
uv run --frozen feedcase eu-pack $C --nation latvia --unpack        # loose files back
```
Options: `--nation`, `--kind hour01 day`, `--from 1991 --to 1995` (years), `--force` (ignore `quiet_hours`).
Never while packing or removing by hand: a `feedcase download` of the same period (manual runs take no lock).

One file without unpacking: `unzip -p germany_hour01_199101.zip 1991/01/15/dwd_Germany_TA_1991011512.txt`; R
`read.table(unz(zip, name), sep = ";", header = TRUE)`; Python `feedcase.stationfile.read_station_file(<loose path>)`.
