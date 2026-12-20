# feedcase

**F**rost, fmi and smhi **E**xtraction and **D**aily aggregation for **CASE**.

feedcase downloads in-situ observations and writes them as CASE station files for
**CASE v3** (`/lustre/storeB/project/metkl/senorge2/case/case_real_v3`), with the
same file names and format as CASE v2:

- MET Norway **Frost v1** (`https://frost-rc.met.no/api/v1/`),
- **FMI** open data (WFS),
- **SMHI** open data (metobs).

It replaces the CASE v2 chain (`CASE.py` + R scripts + gibson + Frost v0, and the
SMHI download run from a workstation). The full design, decisions and test
results are in the project document *CASE v3 — station download with Frost v1
(+ FMI, SMHI)* (`claude/case_v3_frost_v1_design.md`).

Status:
- **0001** — repository skeleton, configuration, CASE file names, station-file writer
  (byte-compatible with CASE v2), merge rule.
- **0002** — daily values from hourly files (06to06, 18to18, 00to00), a port of CASE
  v2's `case_realtime_postproc.R`; byte-identical to the R output on the test days
  (see [docs/aggregation.md](docs/aggregation.md)).
- **0003** — completeness rule per station by default (CASE v2's intended rule): the
  same values as CASE v2, plus the stations CASE v2 drops by mistake.
- **0004** — FMI and SMHI downloads, as CASE v2 (hourly; FMI daily; SMHI official
  daily values, new); FMI byte-identical to CASE v2 on the test hour
  (see [docs/providers.md](docs/providers.md)).
- **0005** — Frost v1 download (hourly, daily; ranked then base; values rounded to the
  CASE v2 decimals; RR_1 from 10-minute values; TAN/TAX from 12-hour values; TAMRR and
  fallbacks from hourly files), see [docs/frost.md](docs/frost.md).
- **0006** — Frost v1 daily values only from sources that reproduce CASE v2 (new:
  TAX/TAN from 10-minute extremes; no TAM/TAX/TAN from hourly files); catch-up asks
  whole days instead of single hours; progress lines.
- **0007** — operational cycles (`feedcase cycle hourly|catchup|daily|dailylate`),
  locks, job logs, summary lines, alerts, SGE wrapper and cron lines, see
  [docs/operations.md](docs/operations.md).
- **0008** — SMHI per-station catch-up (latest-day) once a day only.
- **0009** — `feedcase compare` (CASE v2 / CASE v3, nightly in `dailylate`, reasons for
  every missing CASE v2 station, see [docs/compare.md](docs/compare.md)); Frost v1
  hourly values from base by typeid first (closer to CASE v2); daily runs at the CASE v2
  hours (06–12, 18–20).
- **0010** — compare fixes: only frost/fmi/smhi files, plain `\n` CSV, unreadable CASE v2
  files skipped; `feedcase compare --explain` asks Frost v1 why a Frost station is missing.
- **0011** — `[compare.known_missing]` per element, filled from the 12 Dec 2026 comparison.
- **0012** — monthly files (`raw/month/%Y`, `feedcase monthly`, `monthly` cycle at 01:30
  UTC), see [docs/aggregation.md](docs/aggregation.md#monthly-files).
- **0013** — HTTP 401 retried once (`[http] auth_retries`).
- **0014** — SMHI `corrected-archive` (hourly and daily, CSV), `--elements` and
  `--stations`; SMHI per-station downloads written one element at a time. For the SMHI
  2026 fill, see [docs/providers.md](docs/providers.md#smhi-2026-fill-once-december-2026).
- **0015** — ECA&D day files (`feedcase ecad build | compare | install`, port of
  `case_ecad_archive_by_date.R`, staging + backup, ELEID guard), see [docs/ecad.md](docs/ecad.md).
- **0016** — a reply cut off half-way ("Response ended prematurely") is retried.
- **0017** — Frost hourly RR_1 and RR_010 ranked first (`prefer_hourly_elements`); nightly
  CASE v2 comparison of D−2 and D−7 (was D−1).
- **0018** — `sge/feedcase_ecad.sh`: ECA&D build, compare, install as SGE jobs.
- **0019** — `feedcase copyv2` (CASE v2 history into CASE v3, see [docs/history.md](docs/history.md)),
  `sge/feedcase_run.sh` for long runs; `ecad install` only installs builds not installed
  yet and never removes files of a date without staged files.
- **0020** — copyv2: plain read/write copy with a byte check and one retry; a failed file
  is skipped and listed, not fatal.
- **0021** — DMI (Denmark) stream `dmi`: `dmi_Denmark_*` hourly files (TA, UU, PR, FF, DD,
  FG, RR_1, TAX_1, TAN_1), TAN/TAX from the 12-h extremes, window and monthly files; in
  every cycle; `feedcase download --provider dmi`. See [docs/providers.md](docs/providers.md#dmi-metobs-open-data-no-key-new-in-case-v3-december-2026).

Monitor page: docs/monitor.md. Next: storeA, finis.
Longer notes are in `docs/`; they will become the GitHub wiki at the end.

## Terms

- **Frost v0**: current Frost API (`frost.met.no/observations/v0.jsonld`), used by CASE v2.
- **Frost v1**: new Frost API (`frost-rc.met.no/api/v1/`), used by CASE v3.
- **CASE v2**: current system, data in `case_real_v2/raw/`.
- **CASE v3**: this system, data in `case_real_v3/raw/`.

## Setup on PPI (user klimatop)

feedcase runs with [uv](https://docs.astral.sh/uv/): uv installs Python 3.12 and the
packages listed in `pyproject.toml`, at the exact versions in `uv.lock`, into
`.venv/` inside the repository folder. Nothing depends on PPI modules or on the
system Python (3.6).

```bash
# once: uv itself (static binary) and Python 3.12
#   uv: from https://github.com/astral-sh/uv/releases (uv-x86_64-unknown-linux-gnu.tar.gz)
#       -> ~/.local/bin/uv
~/.local/bin/uv python install 3.12

# in every shell (and in every SGE script): temporary files on Lustre, never /tmp
export PATH=$HOME/.local/bin:$PATH
export TMPDIR=/lustre/storeB/project/metkl/senorge2/case/case_real_v3/run/tmp
export UV_LINK_MODE=copy
mkdir -p $TMPDIR

cd ~/projects/feedcase
uv sync                         # creates .venv from uv.lock
uv run feedcase --version
uv run feedcase check-config --config config/case_v3_storeB.toml --create-tmp
```

Operational (cron/SGE) runs use `uv run --frozen ...`: the versions in `uv.lock` are
used as they are, nothing is resolved or downloaded during a run. Updating packages
is explicit: `uv lock --upgrade`, `uv sync`, `uv run pytest`, commit.

## Tests

```bash
uv run pytest
```

pytest's temporary files never go to /tmp. They go to `--basetemp` if given, else
to `$FEEDCASE_TEST_TMP`, else (on PPI) to
`/lustre/storeB/project/metkl/senorge2/case/case3_test/pytest_feedcase`.

## Configuration

`config/case_v3_storeB.toml` holds every path of the store (strftime patterns, UTC)
and the provider prefixes. For storeA, copy it to `case_v3_storeA.toml` and change
`root`. Every path must be absolute and outside `/tmp`, `/var/tmp`, `/dev/shm`;
`feedcase check-config` checks this.

| key | default (storeB) |
|---|---|
| `root` | `/lustre/storeB/project/metkl/senorge2/case/case_real_v3` |
| `hour01` | `{root}/raw/hour01/%Y/%m/%d` |
| `day` | `{root}/raw/day/%Y/%m/%d` |
| `month` | `{root}/raw/month/%Y` |
| `meta` | `{root}/meta` (station lists) |
| `run` | `{root}/run` (lock files) |
| `tmp` | `{root}/run/tmp` (temporary files, `TMPDIR`) |
| `log` | `{root}/log/%Y/%m` |

Other sections: `[http]` (timeouts, retries), `[frost]` (address, credentials file, area, quality codes, endpoints, base typeid order), `[fmi]` (WFS address, bbox, station
list, request size), `[smhi]` (address, parallel requests, quality codes kept),
`[dem]` (elevation for FMI stations missing from the station list). A `--path
root=...` override moves every path under the root (useful for tests and backfills).

## Daily values from hourly files

```bash
uv run feedcase aggregate --config config/case_v3_storeB.toml --from 2026-12-01 --to 2026-12-03
uv run feedcase monthly --config config/case_v3_storeB.toml --from 2026-11 --to 2026-12    # monthly files
```

Products, windows and rules are those of CASE v2 (`[aggregate]` in the configuration),
with the completeness rule applied per station (`frac_rule = "per_station"`, CASE v2's
intended rule; `"casev2"` reproduces CASE v2's buggy rule exactly); details and how to
re-check against the R output: [docs/aggregation.md](docs/aggregation.md).

## Downloads (Frost v1, FMI, SMHI)

```bash
C=config/case_v3_storeB.toml
uv run feedcase download --config $C --provider frost --what hourly --from 2026-12-12T00 --to 2026-12-12T11
uv run feedcase download --config $C --provider frost --what daily  --from 2026-12-11   # TAMRR needs the hourly files
uv run feedcase download --config $C --provider fmi  --what hourly --from 2026-12-12T00 --to 2026-12-12T11
uv run feedcase download --config $C --provider fmi  --what daily  --from 2026-12-10 --to 2026-12-12
uv run feedcase download --config $C --provider smhi --what hourly                         # latest hour
uv run feedcase download --config $C --provider smhi --what hourly --period latest-day     # last 24 h
uv run feedcase download --config $C --provider smhi --what daily  --period latest-day     # official daily
```

What is downloaded, the time labels and how the files compare with CASE v2:
[docs/frost.md](docs/frost.md), [docs/providers.md](docs/providers.md). Frost v1
needs the credentials file `[frost] credentials` (`user = "<client id>:"`, chmod 600).

## Operations

```bash
uv run feedcase cycle hourly --config config/case_v3_storeB.toml     # what cron runs (via SGE)
uv run feedcase compare --config config/case_v3_storeB.toml --from 2026-12-12   # CASE v2 vs CASE v3
uv run feedcase compare --config config/case_v3_storeB.toml --from 2026-12-12 --explain   # + ask Frost v1 why
```

Cycles, cron lines (`sge/crontab_case_v3.txt`), SGE wrapper (`sge/feedcase_cycle.sh`),
locks, logs and alerts: [docs/operations.md](docs/operations.md).

## Station files

Plain text, `;`-separated, header `sourceId;lon;lat;z;value`, one line per station,
exactly as CASE v2 (R `write.table(..., quote=F, row.names=F, dec=".", sep=";")`):

- numbers with 15 significant digits, fixed or scientific notation, whichever is
  shorter (fixed on a tie), as R does: `27.6733333333333`, `147`, `0.001`, `1e-04`;
- missing values as `NA`;
- station ids as in CASE v2: `METSN18700:0` (Frost), `FMI100683:fmi`, `SMHI98230`.

File names (as CASE v2, plus monthly files):

| kind | folder | name |
|---|---|---|
| hourly | `raw/hour01/%Y/%m/%d/` | `{prefix}_{EL}_%Y%m%d%H.txt` |
| daily, official value | `raw/day/%Y/%m/%d/` | `{prefix}_{EL}_%Y%m%d.txt` |
| daily, CASE window | `raw/day/%Y/%m/%d/` | `{prefix}_{EL}_{HH}to{HH}_%Y%m%d.txt` |
| monthly | `raw/month/%Y/` | `{prefix}_{EL}[_{HH}to{HH}]_%Y%m.txt` |

Prefixes: `frost_Norway`, `fmi_Finland`, `smhi_Sweden`.

### Writing and merging

- Files are written atomically: `<name>.part` in the same folder, then renamed.
- New data are **always merged** with an existing file, by `sourceId`: a station in
  the new data replaces its old line (newest value and coordinates win), a station
  that is only in the old file is kept. Old stations keep their order; new stations
  are added at the end. A file is rewritten only if something changed, and never
  created without stations. Lines read from a file are kept exactly as they were.

## Licence

MET Norway internal use; to be decided.
