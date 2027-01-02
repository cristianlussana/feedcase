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

## DMI (metObs open data, no key; new in CASE v3, December 2026)

`https://opendataapi.dmi.dk/v2/metObs/collections/{station,observation}/items`; no key
(fair use: 500 requests per 5 s, HTTP 429 above); one parameter per request; area = the
CASE box (`[dmi] bbox`). Raw observations (not quality controlled; DMI's quality-controlled
climateData uses the Danish local day and hourly means, so it is not used). Decided
18 Dec 2026 (project doc `case_v3_dmi_design.md`): every station owner, values as DMI
delivers them (no range checks; e.g. UU 101.76 → 102), rounded to the CASE v2 decimals
(TA, PR, FF, FG, RR_1, TAX_1, TAN_1, TAN, TAX 1; UU, DD 0); trace code −0.1 → 0.

| CASE | DMI parameter | file |
|---|---|---|
| TA, UU, PR | `temp_dry`, `humidity`, `pressure_at_sea` at HH:00 | `dmi_Denmark_{EL}_%Y%m%d%H` |
| FF, DD | `wind_speed`, `wind_dir` (10-min means; DD 0 = calm) at HH:00 | |
| FG | `wind_max` (highest 3-s gust in the last 10 min, as FMI) at HH:00 | |
| RR_1 | `precip_past1h` stamped HH (HH−1 → HH) | |
| TAX_1, TAN_1 | `temp_max/min_past1h` stamped HH | |
| TAX, TAN | max/min of `temp_max/min_past12h` at D 06 and D 18 (both needed; 18 → 18 ending D) | `dmi_Denmark_{EL}_%Y%m%d` |
| RR, TAM, TAMRR, … | window files from the hourly files (as FMI/SMHI) | `…_{HH}to{HH}_…` |

Station id `DMI<stationId>` (e.g. `DMI06180`); lon/lat from the observation; z =
`stationHeight` of the station-list entry valid at the observation time. A stamp is the
end of its period. A reply that reaches `limit` is asked again in two halves (by hour).

Step 0 on PPI (18 Dec 2026, test day 16 Dec): 396 DMI stations in the box, 222 active
(Synop 73, Pluvio 67, manual snow 81); stations with a value at 12 UTC: TA 65, UU 60, PR 55,
FF/DD 61, FG 59, RR_1 104, TAX_1/TAN_1 61; 12-h extremes at 06 and 18 UTC for 59–61
stations (also every 3 h as rolling values); `precip_past24h`: no values (no official
daily RR); values arrive 1–2 min after the hour; precip_past1h = sum of the six 10-min
values ending at HH (815 of 815); climateData hourly = metObs hourly at 2 stations.
Tests use these replies (`tests/data/dmi`).

By hand: `uv run --frozen feedcase download --config ... --provider dmi --what hourly
--from 2026-12-16T00 --to 2026-12-16T23` (`--what daily --from 2026-12-16`; `--elements`).
History (metObs bulk zips per month, from 1953) comes later.

## PWS (`pws_Nordic`)
Private weather stations (Netatmo, SVV, Bergen, Luftambulanse, Holfuy, Cordulus) from the MET Nordic hourly station files; daily window files only. See `docs/pws.md`.

## European streams: layout (patch 0033, 29 Dec 2026)
Every non-Nordic national stream (the `[eu]` table: stream -> nation, lowercase English) writes under
`{root}/eu/<nation>/raw/{hour01,day,month}/…` with the usual CASE names and format (e.g.
`eu/lithuania/raw/hour01/2026/12/29/lt_Lithuania_TA_2026122912.txt`). Logs, summary lines and locks
stay in `{root}/log` and `{root}/run`. Aggregation, monthly files and the monitor (separate "Europe"
section) read each stream from its own folder. Files written before 0033 under `raw/` are moved once
with `feedcase eu-move --config … --from-year 2016` (`--dry-run` first; existing destination files win,
missing stations are added; report in `run/eu_move_*.txt`).

Closed months and years can also be in zip files: [archive.md](archive.md).

## Baltic states (`lt_Lithuania`, `lv_Latvia`, `ee_Estonia`; 29 Dec 2026)
Code `feedcase/providers/baltic.py`; step 0 on PPI 29 Dec 2026 (`case3_baltic_step0.py`). No keys.
Values as delivered, rounded to the CASE v2 decimals; precipitation -0.1 -> 0. Daily values are
window files from the hourly files (`[aggregate]`, as DMI).
**Lower priority:** they run only in their own cycles `eu_hourly` (cron 9,39 every hour, hours H-2..H)
and `eu_catchup` (02:50 and 14:50, last 72 h), lock group `eu`, SGE priority -100, separate ALERT state
(`run/eu_hourly_counts.json`), so they never delay or block the Frost/FMI/SMHI/DMI cycles.

| CASE | Lithuania (api.meteo.lt) | Latvia (data.gov.lv) | Estonia (observations XML) |
|---|---|---|---|
| TA | airTemperature | TDRY (at HH) | airtemperature |
| UU | relativeHumidity | RLH | relativehumidity |
| PR | seaLevelPressure | PRSL | – (airpressure: sea level not confirmed) |
| FF / DD / FG | windSpeed / windDirection / windGust | WNS10 / WNDD10 / WPGST | windspeed / winddirection / windspeedmax |
| RR_1 | precipitation | HPRAB (hourly total) | precipitations (last hour) |
| TAX_1 / TAN_1 | – | HATMX / HATMN | – |

- **Lithuania** (LHMT): 52 stations (`LT<code>`, e.g. `LTvilniaus-ams`), hourly at :00 UTC, one request
  per station and day; wind ~25 stations, pressure ~23. No elevation: z from the DEM. History from ~2017
  (earlier days: 404, skipped). eu_hourly asks H-2..H (52-104 requests), eu_catchup the last 72 h.
- **Latvia** (LVGMC, CC0): 34 stations (`LV<STATION_ID>`), stamps in UTC (checked 29 Dec 2026), z from
  the station list. Hourly runs read the operational CSV (last 48 h, 1.5 MB); hours older than 47 h only
  by hand from the archive CSVs (last 365 days, ~300 MB): `feedcase download --provider lv --what hourly
  --from <YYYY-MM-DDTHH> --to <...>`. TAX/TAN windows from HATMX/HATMN (hourly extremes).
- **Estonia** (Keskkonnaagentuur): one snapshot of ~154 stations (many hydrological; TA ~97, RR_1 ~49,
  wind ~40), written for the hour of its timestamp (floored). Id `EE<wmocode>`, else `EE<name>` (ASCII).
  No history and no catch-up: an hour missed by every run of that hour is lost. z from the DEM.

## Italy: ItaliaMeteo / MeteoHub (`italiameteo`, 30 Dec 2026)

Prefix `italiameteo_Italy`, data under `case_real_v3/eu/italy`, Europe section of the monitor.
Own cycles (peculiar API, decided 29 Dec 2026): `it_hourly` (minutes 24 and 54, hours H-2..H) and
`it_catchup` (03:55 and 15:55, last 72 h), lock group `it`, SGE priority -100, ALERT state
`run/it_hourly_counts.json` (TA, RR_1).

- `GET https://meteohub.agenziaitaliameteo.it/api/observations?networks=<net>&q=reftime: >=…,<=…;license:CCBY_COMPLIANT`
  (no space after `license:`), one request per network and per 24 h; 26 networks = all OBS datasets
  except the sea stations `boa` and `marefe` (`[italiameteo] networks`).
- The last 10 days need no login. Older data (archive back-fill) log in with the MeteoHub account:
  `~/.config/case3/italiameteo.cfg`, chmod 600, lines `username=` and `password=`; the token is kept in
  memory only and nothing of it is logged.
- PR: the networks send only station pressure (B10004, Dec 2026), so no PR is written (CASE PR =
  sea level). Precipitation comes as 1-, 5-, 10- or 60-min sums depending on the network; each
  request starts at H-1:01 so every period of the first hour is included.
- 10-minute values in SI units. Hour H = period (H-1, H]: TA (B12101, K → °C), UU (B13003), PR (B10051,
  sea level, Pa → hPa), FF (B11002), DD (B11001) at H:00; FG (B11041) maximum and RR_1 (B13011) sum of
  the values that tile the hour (incomplete hours are not written). `rel = 0` values are dropped.
- Station id `IT<network>_<lat×1e4>_<lon×1e4>` (the API has no station id); elevation from the
  station details (B07030) when present, else the DEM.
- Daily window files from the hourly TA and RR_1 (`[aggregate]`), as Lithuania.
- Archive back-fill, one day at a time with a pause of 2.5 s per request:
  `feedcase download --config C --provider italiameteo --what hourly --from 2025-01-01T00 --to 2025-12-31T23`

## Germany: DWD open data (`dwd`, 30 Dec 2026)

Prefix `dwd_Germany`, data under `case_real_v3/eu/germany`, Europe section of the monitor, no key.
Runs in the eu cycles (`[cycle] eu_providers`).

- `eu_hourly`: the five 10-minute `now` products (today only, ~2860 small zips per run, 4 threads).
  Hour H = (H-1, H]: TA (TT_10), UU (RF_10), FF (FF_10), DD (DD_10) at H:00; RR_1 = sum of the six
  RWS_10; FG = max FX_10; TAX_1/TAN_1 = max TX_10 / min TN_10 (only complete hours).
- `eu_catchup`: hourly `recent` (refreshed once a day): PR = `P` (sea level; the only PR source), and
  TA, UU, RR_1, FF, DD for hours the live runs missed (hour 00 of each day, outages); then DWD's own
  daily values, last 10 days.
- Daily (period check 30 Dec 2026, `case3_dwd_periods.py`): `dwd_Germany_RR_%Y%m%d` = RS of the day
  before (more_precip, 06→06 dated by the start day; RSK of daily/kl where RS is missing);
  `dwd_Germany_TAM_%Y%m%d` = TMK (calendar day). TXK/TNK (calendar day) are not used: TAX/TAN and the
  window files come from the hourly files (`[aggregate]`).
- Station id `DWD<5-digit id>`, lon/lat/z from the `*Beschreibung_Stationen.txt` of each folder.
- History: `feedcase download --provider dwd --what hourly|daily --dwd-period historical --from … --to …`
  (one pass per year; zips kept in `case_real_v3/run/dwd_cache`, so each is downloaded once).

## France: Météo-France (`mf`, 31 Dec 2026)

Prefix `mf_France`, data under `case_real_v3/eu/france`, Europe section of the monitor, eu cycles. Mainland France and
Corsica. `feedcase/providers/meteofrance.py`; step 0 on PPI 31 Dec 2026 (`case3_france_step0.py`).

- **Live**: Package Observations API **v2** (`DPPaquetObs`, not `DPObs`), free key in `[mf] credentials` (`apikey = "..."`,
  chmod 600). One request per hour of data, all stations; values 2–3 minutes after the hour; at most 24 h back. The key
  lasts at most 3 years, the subscription on portail-api.meteofrance.fr 2 years ("Renouveler"): after that HTTP 401 or 403,
  the `mf` steps fail and ALERT lines come.
- **Archive**: "Données climatologiques de base" on data.gouv.fr (no key, Licence Ouverte 2.0), one csv.gz per department and period,
  main and complementary stations (these mostly rain only). Files are looked up through the data.gouv.fr API, never by name:
  the period in the name changes every January. Quality code 2 (doubtful) is left out; a value already written by a live run
  is replaced by the archive's value but not removed.

| CASE | live | archive |
|---|---|---|
| TA, UU, FF, DD | t, u, ff, dd | T, U, FF, DD |
| PR (sea level) | pmer (~170 stations) | PMER |
| FG | raf | FXI3S (3-s gust, Météo-France's reference since 16 June 2026; not FXI) |
| RR_1 | rr1 (−0.1 → 0) | RR1 |
| TAX_1, TAN_1 | tx, tn | TX, TN (extremes within the hour) |

- `eu_hourly`: H−2..H (4 requests). `eu_catchup`: live again H−23..H; in the 14:50 run also the official daily values of the last
  10 days (~43 MB) and, every `mf_archive_every_days` = 1 day, the hourly archive of the last 10 days (~1.1 GB, a few minutes; it has
  ~440 more rain gauges than the API, so RR_1 and `RR_06to06` get these a day late; the day of the
  last good round is in `run/mf_archive_last.txt`; delete that file to have it in the next 14:50 run).
- **Daily, converted to the CASE day definitions** (period check 31 Dec 2026): `mf_France_RR` = RR of the day before (06→06),
  `mf_France_TAN` = TN (18→18), `mf_France_TAM` = TM (00→00), `mf_France_TAXRR` = TX of the day before (06→06). Météo-France's TX
  is not 18→18, so it is never written as TAX: TAX comes only from the hourly extremes (`TAX_18to18`).
- Window files from the hourly files (`[aggregate]`), TAX/TAN/TAXRR/TANRR from TAX_1/TAN_1 (as Latvia).
- Id `MF<8-digit number>` (leading zero kept; Météo-France renumbered stations on 16 April 2026). Heights from the sources, else DEM.
- Values as delivered, no range checks.
- History: `feedcase download --provider mf --what daily|hourly --from … --to …`, then `feedcase aggregate` and `feedcase monthly`.
  Every period is downloaded once and split into `run/mf_cache/<kind>_<period>_<date>/` (one file per month or year); remove
  `run/mf_cache` at the end. Hourly: ~79 000 files per year. `--mf-source live`: hours from the live API by hand.

## UK: Met Office (`ukmo`, 30 Dec 2026)

Prefix `ukmo_UK`, data under `case_real_v3/eu/uk`, Europe section of the monitor, eu cycles. Live data only;
the history (MIDAS Open) and the rain gauges of the Environment Agency and SEPA come separately.

- **AWS bucket** `met-office-land-observations-data` (1-minute data, no account, licence CC BY-SA 4.0): one
  `|`-separated file per station and hour, uploaded about one hour after the hour, sometimes days later, kept
  ~7 days. Hour H: TA, UU = the minute H:00; FF, DD = the 10 minutes ending at H:00 (knots → m/s, vector mean
  direction); RR_1 = sum, TAX_1/TAN_1 = max/min of the 60 minutes ending at H:00. At least 9 of 10 and 54 of 60
  minutes. The value of H:00 arrives at about H+2 h.
- **DataHub Land Observations API** (free key in `[ukmo] credentials`, `apikey = "..."`, 360 calls per day): PR
  (mean sea level, whole hPa) and FG, which the bucket lacks. ~120 stations, one call each, last 48 h, twice a day.
  Its time labels are not the true times: the value labelled H was measured at H−10 min or, at about 40 % of the
  stations, at H+40 min (checked 29–30 Dec 2026 with the temperatures of the bucket). The offset of each station is
  found in every round by matching the temperatures of the last 12 h; the value goes to the nearest hour (so PR and
  FG are 10 or 20 minutes before the hour). No clear offset: the station is left out of that round.
- Met Office checks: relative humidity above 100 % (up to 100.7) → 100; "dew point above temperature" and "missing
  previous data" do not reject a value; range, step, spike and persistence checks do.
- `eu_hourly`: hours H−4..H (~1300 small files); `eu_catchup`: all files uploaded in the last 72 h (by upload time, so
  late files are not lost), then PR and FG. By hand: `feedcase ukmo hourly --from … --to …`,
  `feedcase ukmo late --hours 160` (after a long stop; at most ~7 days), `feedcase ukmo api`.
- Daily: window files from the hourly files (`[aggregate]`, TAX/TAN from TA as Germany). No window-free files: the UK
  climatological day is 09→09 UTC.
- Stations: `feedcase/data/ukmo_stations.csv` (name in the bucket, id, MIDAS number, position, height, API geohash).
  Id `UKMO<MIDAS src_id>`, the same for the later MIDAS history; `UKMO<src_id>b` second sensors at the same place;
  `UKMO<name>` where MIDAS Open has no number. **Never change an id.** Heights missing in the table come from the DEM
  (`[dem] file_global`, 1 km: rough on peaks and coasts). A new station gets `UKMO<name>` and a WARNING in the log.
- `[dem] file_global` (GMTED2010, 30 arc-seconds, global) is used outside the MEPS grid by all European streams that
  take heights from the DEM.

## UK rain gauges: Environment Agency (`ea`, England) and SEPA (`sepa`, Scotland), 30 Dec 2026

Prefixes `ea_England` and `sepa_Scotland`, data under `case_real_v3/eu/uk` next to `ukmo_UK`, eu cycles, no key.
Only precipitation. `feedcase/providers/ukrain.py`.

- **EA**: 15-minute totals, stamp = end of the period. RR_1 = the four totals of the hour, all four needed.
  Live service (`flood-monitoring`, ~850 gauges with 15-minute totals) in `eu_hourly`, only in the run after minute 30,
  because a whole day must be asked (~30 MB); it rewrites all hours of today, so late values get in.
  `eu_catchup`: last 72 h from the live service and the archive service (`hydrology`, ~780 gauges with a quality flag);
  the archive wins, values flagged Suspect or Missing are left out. Values already written by a live run are not
  removed when the archive flags them later.
- **SEPA** (KiWIS, 5000 credits per day; a 72 h request ~22): hourly totals of ~280 gauges in one request, stamp = end.
  Quality code 150 (suspect) is left out. The requests carry `Referer: MET Norway feedcase` (`[sepa] referer`): SEPA
  then counts the credits for us and not for the IP address, as it recommends (anonymous credits run out early).
- Values below 0 or above 60 mm in 15 minutes, 120 mm in 1 hour, 400 mm in 1 day are dropped (the EA live service has
  values up to 2e7 mm).
- Daily: `RR_06to06` from the hourly files (`[aggregate]`). The agencies' own daily totals are 09→09 UTC, dated by the
  start day (checked 29 Dec 2026): written as `RR_09to09` of the next day (end-day label), kept apart because they do not
  match the CASE window; EA only complete days (old EA totals have no share of valid values, valid = invalid =
  missing = 0: there only the quality flag decides). Last 10 days in every `eu_catchup`.
- Ids `EA<stationReference>` (the same in both EA services) and `SEPA<station_no>`. Never change an id. Heights: DEM.
  Some gauges are also in `ukmo_UK` or later in MIDAS under another id.
- By hand and history: `feedcase download --provider ea --what hourly|daily --from … --to …` (archive service, one request
  of ~17 MB per day; oldest gauge 1957) and `--provider sepa …` (10 days per request; ~220 credits per month).
- Monitor: status from RR_1 (`eu_status_element`); one colour per nation, so all UK streams share one and differ by
  marker or hatch (only 7 validated colours).

## Poland: IMGW-PIB (`imgw`), 1 Jan 2027

Prefix `imgw_Poland`, data under `case_real_v3/eu/poland`, no key. Code `feedcase/providers/imgw.py`. Checked with real data on
PPI on 1 Jan 2027 (project doc `case_v3_poland_design.md`). All times of the source are UTC; a stamp is the end of its period.

| CASE | live (10-minute service / synoptic service) | telemetry archive (2008–) | validated archive |
|---|---|---|---|
| TA, UU, FF, DD | value at HH:00 / fills what is missing | B00300S, B00802A, B00702A, B00202A at HH:00 | synop hourly or 3-hourly (1966–), climate stations at 00, 06, 12, 18 (1951–, no DD) |
| PR (sea level) | – / `cisnienie` | – (B00916A is station pressure) | synop PPPM |
| FG | highest of six 10-min maximum winds | the same, B00703A | – (only strong gusts there) |
| RR_1 | sum of six 10-min values, all six needed | B00606S | – (only 6-h sums there) |
| RR, TAX, TAN, TAM | – | – | official daily values, window-free files |

- **The live services hold only the newest values.** `sge/imgw_save.sh` (cron every hour) polls them every 5 minutes for 65 minutes and
  saves the new values in `run/imgw_live` (`[imgw] live_dir`), one small file per poll, removed after 30 days (`keep_days`). `eu_imgw`
  (22:05 UTC) makes the hourly files of the last 48 h from them, after a gap back to its last good run.
- **Interruptions.** While the saver does not run (empty crontab, full queue) the live values are lost; the telemetry archive, which appears
  about a month later, fills those hours (not PR: that comes with the validated synop file, a week after the month). `eu_imgw` fails
  (rc=1) if nothing was saved in the last 3 hours.
- **Archives, every night**: telemetry months that appeared, and validated files of this and last year's folders that appeared or were
  replaced since `[imgw] archive_since`; then the window files, and the monthly files of older months. What is done is noted in
  `run/imgw_archive.json`, each part only after its files are written. IMGW answers a missing telemetry file with HTTP 200 and a page:
  a file counts only if it is a zip. Order: live < telemetry < validated.
- **Day definitions** (checked for 1951–2026): daily rain is 06→06 dated by the start day → `RR` of D+1; maximum and minimum are 18→18,
  end day → `TAX`, `TAN`; the mean belongs to the calendar day → `TAM` (mean of 8 readings at synoptic, of 4 numbers at climate stations).
  **Climate stations until 31 Dec 1970**: the evening reading labelled 18 was made at 20 UTC → hour 20, and maximum and minimum are 20→20 →
  `imgw_Poland_TAX_20to20_*`, `imgw_Poland_TAN_20to20_*` (end day), never mixed with `TAX`, `TAN`.
- Left out: status 8 (not measured), rain sums of several days (status Z, or a total right after days not measured at a rain gauge),
  direction 999 (variable). Status 9 = 0 mm. The rain-gauge files before 2024 have no row for a dry day → 0 mm in months with rows.
  No range checks: values as delivered (the telemetry has e.g. TA -221 in January 2008); quality control comes later.
  No PR for Zakopane, Kasprowy Wierch and Śnieżka: the archive column holds another quantity there (659–1596), and it is empty today.
- **Ids `IMGW<9-digit code>`**, never change them. WMO number 12NNN of the synoptic service = the code 3xxxxxNNN. Positions: where two of
  the lists live / `kody_stacji.csv` / `feedcase/data/imgw_positions.csv` agree within 2 km, else in this order. The last one is from the
  R package `climate` (github.com/bczernecki/climate, MIT licence, © 2020 Czernecki, Głogowski, Nowosad), because IMGW publishes no positions
  of closed stations. Height: live, `kody_stacji.csv`, else the DEM. Stations without a position are not written (logged).
- History by hand, one year per job: `sge/imgw_history.sh daily 1951 2026`, later `hourly`. After an interruption run the same command
  again: finished years are skipped.
- **Terms** (https://danepubliczne.imgw.pl/regulations): products need the line "Źródłem pochodzenia danych jest Instytut Meteorologii i
  Gospodarki Wodnej – Państwowy Instytut Badawczy" and, when the data are processed, "Dane Instytutu Meteorologii i Gospodarki Wodnej –
  Państwowego Instytutu Badawczego zostały przetworzone".

## Netherlands: KNMI (`knmi`), 2 Jan 2027

Prefix `knmi_Netherlands`, data under `case_real_v3/eu/netherlands`. Code `feedcase/providers/knmi.py`. Checked with real data on PPI on
2 Jan 2027 (project doc `case_v3_netherlands_design.md`). Source: KNMI Data Platform, Open Data API; free key in `[knmi] credentials`
(`apikey = "..."`, chmod 600). Licence CC BY 4.0: name KNMI as the source. Quota 1000 requests per hour; one account only (KNMI's fair use).

| CASE | 10-minute files (not validated, ~15 min late) | hourly files (unvalidated ~04:30 UTC the next day; validated mostly the next morning) |
|---|---|---|
| FF, DD | **ff, dd at HH:00** | FF, DD (whole m/s, 10 degrees): only stations the file lacks |
| FG | **highest of the six gff** | FX (whole m/s): only stations the file lacks |
| TAX_1, TAN_1 | **highest tx, lowest tn of the six** | – |
| TA, UU | ta (else t10), rh (else rh10) at HH:00: only stations the file lacks | **T, U** |
| PR (sea level) | pp at HH:00, as above | **P** |
| RR_1 | R1H at HH:00, as above | **RH** |

- **Bold = the main source**, which replaces what is there. The other one only adds stations, so the order in which files come does not
  matter: values are there the same night and are replaced by the (validated) hourly ones when those appear. Not done: a value that KNMI
  removes in the validated file stays, and corrections of the wind in validated files are not taken over.
- **Time stamps**: UTC, end of the interval inside the file. The NAME of hourly and daily files has the start
  (`hourly-observations-20270101-23.nc` = hour 00 of 2 Jan), of 10-minute files the end. The time inside is used; an unexpected one is an error.
- **Every night** (`eu_knmi`, 22:35 UTC): the 10-minute files of the last 48 h (~290 requests), then every hourly, daily and gauge file of the
  last 40 days (`back_days`, not before `files_since`) that is new or was replaced, newest first; a validated file hides the unvalidated one.
  Files read are noted in `run/knmi_files.json` (delete it to have them all again). With fewer than `keep_requests` requests left in the hour the job
  stops there, without an error, and goes on the next night. A used-up quota is answered with HTTP 403 "Quota exceeded": the job fails (rc=1) and the
  next night reads back to the last good run.
- **After a gap** the 10-minute files go back at most 96 h (quota); the hourly files fill older hours, with coarse wind and no TAX_1/TAN_1. Better
  values for such a period, by hand: `feedcase download --provider knmi --what hourly --from ... --to ...`, then `feedcase aggregate`.
- **Daily**: window files from the hourly ones, TAX/TAN/TAXRR/TANRR from TAX_1/TAN_1 (as France). `knmi_Netherlands_TAM` = KNMI's TG (00-24 UTC). KNMI's TN, TX
  and RH are also 00-24 UTC, which is not the CASE day → not written.
- **Volunteer rain gauges** (`regensom_*.txt`, ~170-210 gauges a day, once a day, not validated): 08→08 UTC, dated by the end day →
  `knmi_Netherlands_RR_08to08_*`, never mixed with `RR_06to06`. Ids `KNMIN<number>`; positions in whole km of the Dutch grid (so up to ~0.7 km off),
  height from the DEM.
- Ids `KNMI<WMO number>` = last five digits of the WIGOS id. ~48 stations with temperature, 33 with rain, ~60 with wind, incl. the North Sea platforms
  (their height is that of the deck). Left out: the Caribbean stations (`bbox`) and direction 990 (variable). No range checks.
- History (hourly from 1951, daily from 1901, 10-minute from 2012) is a separate step: with the normal key it takes weeks; KNMI gives a bulk key by e-mail,
  good for one download of a data set. `feedcase download --provider knmi` waits by itself when the quota is used up.

## One job per European country (1 Jan 2027)

Every European stream runs in its own cycle `eu_<stream>` (`eu_dwd`, `eu_mf`, `eu_ukmo`, `eu_ea`, `eu_sepa`,
`eu_italiameteo`, `eu_lt`, `eu_lv`, `eu_ee`): own lock, own log file and summary line, own ALERT state
(`run/eu_<stream>_counts.json`), own cron line (`sge/crontab_case_v3.txt`), SGE priority -100. One failing or slow
server therefore never delays another country.

- **Once a day, in the night 18–06 UTC**, spread over the hours (a new country takes a free half hour).
  Exceptions: Estonia **hourly** (its source is a snapshot of the current hour), Latvia twice (its operational
  file holds 48 h), Met Office twice (20:05 and 04:05 UTC: PR and FG come from the DataHub API, which keeps
  48 h and has no archive).
- Each job reads the last `[cycle] eu_country_hours` (48; per stream `eu_country_hours_by`: Italy 72, Estonia 3,
  Met Office 5 by observation time) and then the stream's own catch-up: DWD hourly `recent` and the official daily
  values; France the live API (H−23), the official daily values and the hourly archive (every night); Met Office the
  files uploaded in the last 72 h and the DataHub API; EA/SEPA the last 72 h and their daily totals.
- **After a gap** (PPI maintenance, outage) a country job reads back to its last good run
  (`run/eu_<stream>_last_ok.txt`) + 3 h, both the normal window and the catch-up, capped at what the source keeps
  (`[cycle] eu_country_max_hours_by`: Estonia 3 h (snapshot, lost), Latvia 47 h (operational file; older hours from
  the archive file by hand), Met Office 7 days (bucket; PR and FG from the 48-h API are lost), Italy 10 days (job
  time; older by hand), DWD, Lithuania, EA, SEPA 30 days; Poland 29 days (saved live values); Netherlands 4 days (10-minute files; its hourly files 40 days); France has its own rule, up to 60 days). Longer gaps:
  `feedcase download … --from … --to …` by hand.
- A new country: a provider module, a config block, a line in `[eu]`, one cron line `eu_<stream>`.
- Monitor: the Europe jobs figure shows one series per country job (the stream's colour and marker); the status
  limits allow about a day; the TA, stream and density maps use 12 UTC of yesterday, an hour every stream has (`[monitor] eu_extra_lag_h`); `eu_expected_jobs` = 36 (8 daily jobs, Latvia and Met Office 2, Estonia 24).
- `eu_hourly`, `eu_catchup`, `it_hourly`, `it_catchup` still exist for the change-over; they are no longer in the crontab.
