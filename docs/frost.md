# Frost v1 download

`feedcase download --provider frost --what hourly|daily` writes the CASE v2 Frost files
(`frost_Norway_*`) from Frost v1 (`https://frost-rc.met.no/api/v1`).

## Credentials

A curl config file with one line `user = "<client id>:<secret>"` (the CASE v2 client
id works, with an empty secret), `chmod 600`, outside the repo; its path is
`[frost] credentials` (default `~/.config/case3/frost_curl.cfg`). The id is sent as an
HTTP basic-auth header, never in URLs or logs.

## Requests

Whole area (polygon lon 4–34, lat 54–72), `levels=all`, `sensors=all`,
`qualitycodes=all`, explicit `elementids`, never `itemlimit` (it truncates silently).
Each request goes to **`obs/ranked/get` and `obs/base/get`** (ranked drops stations that
base has, e.g. 40 of 52 missing Norwegian TA stations on 1 Dec 2026). Which series wins
(patch 0009, checked against CASE v2 on 1 and 12 Dec 2026):
- hourly values (`[frost] prefer_hourly = "base"`): base series in the typeid order of
  `[frost] base_typeids`, ranked only for stations base lacks. Ranked can pick another
  series than Frost v0 did (SN85890 PR: ranked = typeid 342 = 1017.2, CASE v2 = typeid
  501 = 1017.4); base-first is equal or better for TA, UU, PR, FF, DD;
- exceptions per element (`[frost] prefer_hourly_elements`, patch 0017): RR_1 and RR_010
  ranked first. Whole days 13 and 14 Dec 2026 against CASE v2 (`case3_prefer_check.py`):
  equal values base / ranked — TA 12248 / 12233 and 12180 / 12162, TA_010 14943 / 14934
  and 15015 / 15009, PR 4197 / 4174 and 4191 / 4167, RR_1 16584 / 16584 and
  16037 / 16048 (SN26975: base typeid −504 = 0 before −4 = 0.7 = ranked = CASE v2);
  UU, FF, DD, RR_010 equal;
- daily values (`prefer_daily = "ranked"`): ranked first, then base by typeid
  (base-first would change 3 RR values of 1 Dec, e.g. SN26580 typeid −504 = 1.9 instead
  of −4 = 2.2 = CASE v2).

| request | time | elements |
|---|---|---|
| hourly H, instant | `H:00` | air_temperature, relative_humidity, air_pressure_at_sea_level, wind_speed, wind_from_direction, wind_speed_of_gust, wind_from_direction_of_gust, sum(precipitation_amount PT1H), max/min(air_temperature PT1H) |
| hourly H, 10-minute precipitation | `H−0:50 / H+0:10` | sum(precipitation_amount PT10M) |
| daily D | `D 00 / D+1 00` | sum(precipitation_amount P1D), mean(air_temperature P1D), max/min(air_temperature PT12H) |
| daily D, 10-minute extremes | `D−1 18:00 / D 18:10` | max/min(air_temperature PT10M) |

So 4 requests per hour and 4 per day (each whole-area request takes 5–60 s; on
11–12 Dec 2026 about 21 s on average, 0 retries).

**Catch-up** (more than `[frost] instant_max_hours` hours, default 6): one interval
request per `chunk_hours` hours (default 24; Frost v1 answers 503 for 3 days of all
elements) for the instant elements and one for the 10-minute precipitation, ranked and
base; the values at HH:00 are taken from the 1-minute series. One day then costs 4
requests instead of 96 (33 minutes on 11–12 Dec 2026).

**Elements per request** (`[frost] max_elements_per_request`, 5 since 2 January 2027; 0 = all
in one request): since 1 January 2027 Frost v1 answers HTTP 503 after about 2 minutes to the
whole-area request with all 10 hourly elements. With 5, the instant elements take two requests
per endpoint, so 6 requests per hour instead of 4. A request that still fails after its retries
is split in halves; an element that fails alone is skipped with a warning in the job log.

**Today only as single times** (`[frost] today_single_times`, 2 January 2027): Frost v1 hangs
(HTTP 504 after 5 minutes) on every longer interval that reaches into the current UTC day, also
6 hours or RR alone; single times of today and intervals before today work. So:
- daily values of today: RR at 06:00; from 18 UTC also the 12-hour extremes at 06:00 and 18:00.
  TAM, and TAX/TAN of the stations that need the 10-minute extremes (~230, mostly road weather
  stations), come after midnight (`dailylate`);
- catch-up: the intervals stop at midnight; of today only hours that lack one of the ten usual
  files are asked, one by one, the oldest first, at most `today_max_hours` (4) per run.
`feedcase download` follows the same rules (more than 6 hours of today: ask them in parts).
Set the key to `false` when Frost is healthy again.

**Time limit**: in a cycle no Frost request goes on later than `[cycle] frost_max_minutes` (40)
after the start of the job. The step is then `FAIL`, the files written before it stay and are
aggregated, and the job ends normally and releases its lock.

## Selection and values

- Sensor 0; the element's standard level (TA, UU, precipitation, extremes 200 cm;
  wind 1000 cm; PR none), else a series without level.
- Quality codes kept: `[frost] qualitycodes` (CASE v2: 0, 1, 2, 5, 6, missing).
- **Values are rounded half up to the CASE v2 decimals** (decided 12 Dec 2026): TA,
  TA_010, PR, FF, FG, RR, RR_1, RR_010, TAX_1, TAN_1, daily values 1 decimal; UU, DD,
  DG 0 decimals. 32-bit float noise is removed first (9.649999618 → 9.65 → 9.7).
- Precipitation −1 (no precipitation) is written as 0.
- Station id `METSN<stationid>:0`; lon/lat/z from the station location valid at the
  observation time (Frost v1 gives 6 decimals, CASE v2 had 7: < 0.1 m).

| CASE file | from Frost v1 |
|---|---|
| TA, UU, PR, FF, DD, FG, DG (hour01) | value at H:00 (TA/UU/PR are 1-minute series) |
| TA_010 (hour01) | TA from 1- or 10-minute series |
| RR_010 (hour01) | sum of the six 10-minute values H−0:50…H:00, each rounded to 0.1 first, ≥ 5 values (gibson rule) |
| RR_1 (hour01) | the PT1H value; where none, the RR_010 sum |
| TAX_1, TAN_1 (hour01, new) | max/min(air_temperature PT1H) stamped H |
| RR (day D) | P1D stamped D 06:00 (06 → 06, end day) |
| TAM (day D) | P1D stamped D 23:00 (calendar day) |
| TAX, TAN (day D) | max/min of the PT12H values stamped D 06 and D 18 (both needed); else max/min of the 10-minute extremes over D−1 18:00 < t ≤ D 18:00, at least 130 of 144 (road weather stations) |
| TAMRR (day D) | mean of the CASE v3 hourly TA D−1 07…D 06 (not in Frost v1), CASE v2 aggregation rules (single gaps filled, ≥ 22 of 24 hours), rounded to 1 decimal; so the hourly download of those hours must run first |

**Rule (decided 12 Dec 2026): values as close as possible to CASE v2; downloaded
variables stay downloaded, aggregated ones stay aggregated.** A source is used only if
it reproduces CASE v2's values where both have the station:
- TAX/TAN from the 10-minute extremes: equal to CASE v2 at 152 of 152 stations
  (11 Dec 2026; the window (18:00, 18:00] — [18:00, 18:00) gives 129/138 of 152);
- TAMRR from hourly TA: equal at 500 of 506 stations (12 Dec 2026);
- **not used**: TAM from hourly TA (CASE v2 TAM = TAM_00to00 at only 139 of 529
  stations, 10 Dec 2026) and TAX/TAN from hourly values (CASE v2 TAX = TAX_18to18 at
  57 of 448, 11 Dec 2026): CASE v2's are not hourly aggregates.

## Check against CASE v2 (1 Dec 2026, real replies, `tests/data/frost`)

Whole area, 12 UTC, CASE v2 Norwegian stations (SE/FI stations come from FMI/SMHI):

| file | CASE v3 | CASE v2 | same value | value differs | CASE v2 station missing |
|---|---|---|---|---|---|
| TA | 994 | 693 (538 NO) | 525 | 1 | 13 |
| UU | 884 | 552 | 404 | 1 | 6 |
| PR | 191 | 305 | 178 | 2 | 2 |
| FF | 632 | 464 | 303 | 0 | 9 |
| DD | 625 | 432 | 293 | 0 | 1 |
| RR_1 | 787 | 873 | 766 | 1 | 8 |
| RR_010 | 570 | 562 | 560 | 0 | 2 |
| TA_010 | 959 | 663 | 606 | 2 | 55 |
| RR (day) | 596 | 605 | 588 | 3 | 14 |
| TAM (day) | 939 | 944 | 744 | 125 | 75 |
| TAN, TAX (day) | 458 | 495, 493 | all | 0 | 38 |

- The value differences are data changed in Frost after the CASE v2 download (e.g.
  RR 1.8 vs 23.2 at SN26852), except **TAM**: Frost v1's daily mean differs by ±0.1 °C
  from Frost v0's at 125 stations (and by 3.6 and 7.1 °C at SN87117 and SN52452).
- **Norwegian stations of CASE v2 that are not in Frost v1 at all** (neither ranked
  nor base, any level, sensor, typeid) on 1 Dec 2026 12 UTC — to report to the Frost
  team: TA 19825, 21680, 26500, 29350, 33890, 43380, 44190, 49085, 50539, 50570, 80707,
  84500; TA_010 (10-minute stations, mostly road weather stations) 2480, 2830, 4827,
  4950, 11060, 12291, 13110, 18240, 21680, 24665, 26450, 27065, 27130, 30242, 30246,
  30280, 30305, 31560, 31700, 34095, 34115, 34680, 37580, 37600, 43380, 43530, 47445,
  48069, 49085, 50507, 50527, 54770, 55725, 57030, 57789, 57830, 61310, 63725, 67270,
  67650, 76933, 78170, 80707, 88628, 90305, 90630, 91460, 91685, 91690, 91695, 91715,
  91728, 93170, 94430, 99670.

11 Dec 2026 (live, PPI): RR 556 in both, 2 differ; TAM 934 in both, 210 differ (Frost
v1's daily mean, up to 1.7 °C); TAN/TAX 448/449 in both, 1/0 differ, 180 CASE v2
stations missing before the 10-minute source (152 of them come back with it; 28 have
no 10-minute extremes in Frost v1).
