
# ERR — Data Observations & Research Log

## 1. XKDR Dataset Metadata

**Date inspected:** 16 November 2026

| Metric | Observed value |
|---|---:|
| Measurement rows | 196,521,834 |
| Stations | 558 |
| Parameters | 15 |
| Months covered | 207 |
| First month | January 2009 |
| Last month | March 2026 |
| Export timestamp | 30 September 2026 |
| Access tier | Full |

### Observation 1.1 — Dataset freshness

The export timestamp is September 30, 2026, but the latest measurement month is March 2026.

The export timestamp must not be interpreted as the latest observation date.

**Implication:** XKDR needs to be evaluated as a historical data source, not assumed to provide live observations.

---

## 2. Mumbai Station Exploration

**Endpoint:** `/v1/stations?city=Mumbai`

**Records returned:** 31

### Observation 2.1 — Station coverage

The returned station records contain:
- Station identifiers.
- Station names.
- Geographic coordinates.
- First and last observation timestamps.
- Available pollutants.
- Measurement counts.

Most CPCB station records have their latest observations around August–September 2025.

The US Embassy Mumbai record ends on March 3, 2025.

### Observation 2.2 — Multiple station identifiers

Some stations have different identifiers despite sharing identical or nearly identical coordinates.

Example:
- Bandra Kurla Complex — IITM
- Bandra Kurla Complex — MPCB

**Open question:** Are these independent monitoring instruments, duplicate records or separate data streams?

Do not merge them without investigating their provenance.

---

## 3. Vile Parle West — Initial Measurement Analysis

**Station:** Vile Parle West  
**Station ID:** `site_5106`  
**Source:** CPCB CAAQM

Station metadata:
- First observation: June 3, 2019
- Last observation: August 30, 2025
- Total station records: 514,848

### Observation 3.1 — Seven-day hourly sample

Period: August 24–30, 2025

| Metric | PM2.5 | PM10 |
|---|---:|---:|
| Records received | 110 | 110 |
| Expected hours | 168 | 168 |
| Coverage | 65.48% | 65.48% |
| Missing hours | 58 | 58 |
| Average concentration | 10.41 | 41.61 |
| Unit | µg/m³ | µg/m³ |

### Observation 3.2 — Missing data

For both pollutants:
- Internal missing hours: 37
- Trailing missing hours: 21
- First observation: August 24, 00:00
- Last observation: August 30, 02:00

Both pollutants have identical missing timestamps in this sample.

**Possible explanation:** The pollutants may share a common reporting pattern or data outage.

This is a hypothesis, not a confirmed cause.

### Observation 3.3 — Underlying observation count

Every returned hourly aggregate had `n = 1`.

This indicates one underlying measurement per hourly aggregate.

It does not establish continuous monitoring throughout each hour.

---

## 4. Multi-Station Data-Quality Comparison

**Script:** `src/ingestion/compare_station_quality.py`  
**Period:** 2025-08-24 to 2025-08-30  
**Aggregation:** hourly  
**Expected hours per pollutant per station:** 168  
**Stations:** Vile Parle West (`site_5106`), Chakala–Andheri East (`site_5399`), Malad West (`site_5102`)  
**Pollutants:** PM2.5 and PM10  
**Total API records returned:** 833  
**Truncated:** false  

### Observation 4.1 — Seven-day hourly comparison

| Station | Pollutant | Received | Expected | Coverage | Missing | Internal gaps | Trailing gaps | Average concentration | Duplicates |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Vile Parle West | PM2.5 | 110 | 168 | 65.48% | 58 | 37 | 21 | 10.41 | 0 |
| Vile Parle West | PM10 | 110 | 168 | 65.48% | 58 | 37 | 21 | 41.61 | 0 |
| Chakala–Andheri East | PM2.5 | 153 | 168 | 91.07% | 15 | 15 | 0 | 12.40 | 0 |
| Chakala–Andheri East | PM10 | 167 | 168 | 99.40% | 1 | 1 | 0 | 45.30 | 0 |
| Malad West | PM2.5 | 140 | 168 | 83.33% | 28 | 25 | 3 | 8.97 | 0 |
| Malad West | PM10 | 153 | 168 | 91.07% | 15 | 12 | 3 | 27.35 | 0 |

### Observation 4.2 — Sample findings

*Note: These findings reflect a single seven-day historical sample (2025-08-24 to 2025-08-30) and should not be treated as permanent station reliability rankings.*

1. Chakala–Andheri East had the highest coverage in this sample.
2. Malad West had intermediate coverage.
3. Vile Parle West had the lowest coverage.
4. All six combinations reported zero duplicate timestamps.
5. Vile Parle West had identical missing timestamps for PM2.5 and PM10.

---

## 5. Historical Data-Quality Stability (2024 Four-Window Sample)

**Script:** `src/ingestion/compare_historical_quality.py`

**Aggregation:** hourly (`168` expected hours per pollutant per station per window)

**Stations:** Vile Parle West (`site_5106`), Chakala–Andheri East (`site_5399`), Malad West (`site_5102`)

**Pollutants:** PM2.5 and PM10

**Windows:**
- Winter: `2024-01-15` to `2024-01-21` (`937` rows returned, `truncated=False`)
- Summer / Pre-Monsoon: `2024-04-15` to `2024-04-21` (`869` rows returned, `truncated=False`)
- Southwest Monsoon: `2024-08-24` to `2024-08-30` (`657` rows returned, `truncated=False`)
- Post-Monsoon: `2024-11-11` to `2024-11-17` (`556` rows returned, `truncated=False`)

*Note: These results reflect a four-window 2024 historical sample and measure data availability only, not measurement accuracy. They do not establish a permanently most reliable station.*

### Observation 5.1 — Four-window hourly comparison

| Season | Station | Pollutant | Raw | Unique/Exp | Dups | Coverage | Missing | Internal | Trailing | Avg Conc | First Observation | Last Observation |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| Winter | Vile Parle West | PM2.5 | 167 | 167/168 | 0 | 99.40% | 1 | 1 | 0 | 33.91 | 2024-01-15 00:00 | 2024-01-21 23:00 |
| Winter | Vile Parle West | PM10 | 167 | 167/168 | 0 | 99.40% | 1 | 1 | 0 | 73.65 | 2024-01-15 00:00 | 2024-01-21 23:00 |
| Winter | Chakala–Andheri East | PM2.5 | 131 | 131/168 | 0 | 77.98% | 37 | 37 | 0 | 16.28 | 2024-01-16 13:00 | 2024-01-21 23:00 |
| Winter | Chakala–Andheri East | PM10 | 167 | 167/168 | 0 | 99.40% | 1 | 1 | 0 | 67.57 | 2024-01-15 00:00 | 2024-01-21 23:00 |
| Winter | Malad West | PM2.5 | 152 | 152/168 | 0 | 90.48% | 16 | 16 | 0 | 26.35 | 2024-01-15 00:00 | 2024-01-21 23:00 |
| Winter | Malad West | PM10 | 153 | 153/168 | 0 | 91.07% | 15 | 15 | 0 | 90.04 | 2024-01-15 00:00 | 2024-01-21 23:00 |
| Summer / Pre-Monsoon | Vile Parle West | PM2.5 | 162 | 162/168 | 0 | 96.43% | 6 | 6 | 0 | 37.54 | 2024-04-15 00:00 | 2024-04-21 23:00 |
| Summer / Pre-Monsoon | Vile Parle West | PM10 | 163 | 163/168 | 0 | 97.02% | 5 | 5 | 0 | 122.54 | 2024-04-15 00:00 | 2024-04-21 23:00 |
| Summer / Pre-Monsoon | Chakala–Andheri East | PM2.5 | 150 | 150/168 | 0 | 89.29% | 18 | 18 | 0 | 61.40 | 2024-04-15 00:00 | 2024-04-21 23:00 |
| Summer / Pre-Monsoon | Chakala–Andheri East | PM10 | 126 | 126/168 | 0 | 75.00% | 42 | 42 | 0 | 141.30 | 2024-04-15 00:00 | 2024-04-21 23:00 |
| Summer / Pre-Monsoon | Malad West | PM2.5 | 137 | 137/168 | 0 | 81.55% | 31 | 31 | 0 | 40.01 | 2024-04-15 00:00 | 2024-04-21 23:00 |
| Summer / Pre-Monsoon | Malad West | PM10 | 131 | 131/168 | 0 | 77.98% | 37 | 37 | 0 | 102.78 | 2024-04-15 00:00 | 2024-04-21 23:00 |
| Southwest Monsoon | Vile Parle West | PM2.5 | 168 | 168/168 | 0 | 100.00% | 0 | 0 | 0 | 10.55 | 2024-08-24 00:00 | 2024-08-30 23:00 |
| Southwest Monsoon | Vile Parle West | PM10 | 168 | 168/168 | 0 | 100.00% | 0 | 0 | 0 | 49.19 | 2024-08-24 00:00 | 2024-08-30 23:00 |
| Southwest Monsoon | Chakala–Andheri East | PM2.5 | 0 | 0/168 | 0 | 0.00% | 168 | 0 | 0 | N/A | N/A | N/A |
| Southwest Monsoon | Chakala–Andheri East | PM10 | 0 | 0/168 | 0 | 0.00% | 168 | 0 | 0 | N/A | N/A | N/A |
| Southwest Monsoon | Malad West | PM2.5 | 156 | 156/168 | 0 | 92.86% | 12 | 12 | 0 | 12.90 | 2024-08-24 00:00 | 2024-08-30 23:00 |
| Southwest Monsoon | Malad West | PM10 | 165 | 165/168 | 0 | 98.21% | 3 | 3 | 0 | 47.49 | 2024-08-24 00:00 | 2024-08-30 23:00 |
| Post-Monsoon | Vile Parle West | PM2.5 | 135 | 135/168 | 0 | 80.36% | 33 | 33 | 0 | 37.21 | 2024-11-11 00:00 | 2024-11-17 23:00 |
| Post-Monsoon | Vile Parle West | PM10 | 143 | 143/168 | 0 | 85.12% | 25 | 25 | 0 | 139.89 | 2024-11-11 00:00 | 2024-11-17 23:00 |
| Post-Monsoon | Chakala–Andheri East | PM2.5 | 0 | 0/168 | 0 | 0.00% | 168 | 0 | 0 | N/A | N/A | N/A |
| Post-Monsoon | Chakala–Andheri East | PM10 | 0 | 0/168 | 0 | 0.00% | 168 | 0 | 0 | N/A | N/A | N/A |
| Post-Monsoon | Malad West | PM2.5 | 148 | 148/168 | 0 | 88.10% | 20 | 20 | 0 | 55.82 | 2024-11-11 00:00 | 2024-11-17 23:00 |
| Post-Monsoon | Malad West | PM10 | 130 | 130/168 | 0 | 77.38% | 38 | 38 | 0 | 172.16 | 2024-11-11 00:00 | 2024-11-17 23:00 |

### Observation 5.2 — Cross-window coverage summary

| Station | Pollutant | Winter | Summer / Pre-Monsoon | Southwest Monsoon | Post-Monsoon | Four-Window Mean Coverage |
|---|---|---:|---:|---:|---:|---:|
| Vile Parle West | PM2.5 | 99.40% | 96.43% | 100.00% | 80.36% | 94.05% |
| Vile Parle West | PM10 | 99.40% | 97.02% | 100.00% | 85.12% | 95.39% |
| Chakala–Andheri East | PM2.5 | 77.98% | 89.29% | 0.00% | 0.00% | 41.82% |
| Chakala–Andheri East | PM10 | 99.40% | 75.00% | 0.00% | 0.00% | 43.60% |
| Malad West | PM2.5 | 90.48% | 81.55% | 92.86% | 88.10% | 88.24% |
| Malad West | PM10 | 91.07% | 77.98% | 98.21% | 77.38% | 86.16% |

*Note: `Four-Window Mean Coverage` is the arithmetic mean of coverage across all four selected seven-day calendar windows, including windows with zero observations.*

### Observation 5.3 — Evidence-based findings (2024 sample)

1. **Station completeness varies substantially across time:** Vile Parle West (`site_5106`) had the lowest coverage in the August 2025 sample (65.48%), yet achieved the highest mean coverage across the four 2024 windows (94.05% PM2.5, 95.39% PM10, including 100.00% in Southwest Monsoon 2024).
2. **Extended outage at Chakala–Andheri East (`site_5399`):** Although `site_5399` had the highest coverage in the August 2025 sample, it returned 0/168 records (0.00%) for both PM2.5 and PM10 in both the Southwest Monsoon and Post-Monsoon 2024 windows.
3. **Consistent intermediate coverage at Malad West (`site_5102`):** Malad West maintained 77.38%–98.21% coverage across all four 2024 windows (mean 88.24% PM2.5, 86.16% PM10).
4. **Zero duplicate timestamps:** All 24 station–pollutant–window combinations reported `0` duplicate timestamps, and all timestamps were naive IST as specified by XKDR metadata.

---

## 6. Single-Month DuckDB Validation (August 2024)

**Script:** `src/ingestion/validate_duckdb_month.py`

**Target Partition:** `v1/measurements/year=2024/month=08/data.parquet` (`6,096,671` total rows, `10,494,768` bytes / ~10.01 MiB)

**Partition Scope Correction:** June 2019 through November 2026 comprises **90 calendar months** (`713.88 MB` total across those 90 Parquet files), not 95 (which had included `2019-01` through `2019-05`).

### Observation 6.1 — Remote HTTP Range & DuckDB `httpfs` Verification

- `HEAD` on `v1/measurements/year=2024/month=08/data.parquet` returned HTTP `200`, `Accept-Ranges: bytes`, `Content-Length: 10494768`.
- `Range: bytes=0-63` returned HTTP `206 Partial Content` with Parquet magic bytes `PAR1`.
- DuckDB `EXPLAIN ANALYZE` (`httpfs`) transferred `3.2 MiB` (`Data Read: 3.3 MB`) across `1` `HEAD` and `7` `GET` Range requests in `2.57s`, returning `2,678` filtered rows out of `6,096,671` (~68% byte reduction vs. full-file download).

### Observation 6.2 — August 2024 Raw Cadence & Completeness (`744` Expected Hours)

| Station | Pollutant | Raw | Nulls | UniqTS | Dups | UniqHr | Obs/Hr (min-max) | Gap Min (min/med/max) | Lead/Int/Trail | MaxGapHr | First Observation | Last Observation |
|---|---|---:|---:|---:|---:|---:|---|---|---|---|---|---|
| Vile Parle West (`site_5106`) | PM2.5 | 678 | 0 | 678 | 0 | 678 | 1-1 | 60/60/1620 | 0/66/0 | 26 | 2024-08-01 00:00 | 2024-08-31 23:00 |
| Vile Parle West (`site_5106`) | PM10 | 672 | 0 | 672 | 0 | 672 | 1-1 | 60/60/1620 | 0/72/0 | 26 | 2024-08-01 00:00 | 2024-08-31 23:00 |
| Chakala–Andheri East (`site_5399`) | PM2.5 | 0 | 0 | 0 | 0 | 0 | N/A | N/A | EMPTY(744) | 744 | N/A | N/A |
| Chakala–Andheri East (`site_5399`) | PM10 | 0 | 0 | 0 | 0 | 0 | N/A | N/A | EMPTY(744) | 744 | N/A | N/A |
| Malad West (`site_5102`) | PM2.5 | 646 | 0 | 646 | 0 | 646 | 1-1 | 60/60/1020 | 0/98/0 | 16 | 2024-08-01 00:00 | 2024-08-31 23:00 |
| Malad West (`site_5102`) | PM10 | 682 | 0 | 682 | 0 | 682 | 1-1 | 60/60/1020 | 0/62/0 | 16 | 2024-08-01 00:00 | 2024-08-31 23:00 |

**Cadence finding:** All observed records for `site_5106` and `site_5102` in August 2024 have strictly `1` observation per hour (`min=1, max=1`), `0` nulls, `0` duplicate timestamps, and a minimum/median consecutive interval of `60` minutes. This confirms that hourly availability is an appropriate metric for these series in this month.

### Observation 6.3 — Baseline Reproduction (`2024-08-24` to `2024-08-30`, `168` Hours)

| Station | Pollutant | DuckDB Raw | DuckDB Hrs | API Hrs | DuckDB Mean | API Mean | Match? |
|---|---|---:|---:|---:|---:|---:|---|
| Vile Parle West (`site_5106`) | PM2.5 | 168 | 168/168 | 168/168 | 10.55 | 10.55 | YES |
| Vile Parle West (`site_5106`) | PM10 | 168 | 168/168 | 168/168 | 49.19 | 49.19 | YES |
| Chakala–Andheri East (`site_5399`) | PM2.5 | 0 | 0/168 | 0/168 | N/A | N/A | YES |
| Chakala–Andheri East (`site_5399`) | PM10 | 0 | 0/168 | 0/168 | N/A | N/A | YES |
| Malad West (`site_5102`) | PM2.5 | 156 | 156/168 | 156/168 | 12.90 | 12.90 | YES |
| Malad West (`site_5102`) | PM10 | 165 | 165/168 | 165/168 | 47.49 | 47.49 | YES |

### Observation 6.4 — Limitations & Unresolved Questions

1. **Cadence in other months:** While August 2024 is strictly hourly (`1` obs/hr) for `site_5106` and `site_5102`, the multi-month script should still check `Obs/Hr` per month in case sub-hourly intervals appear in earlier years.
2. **Data availability vs. accuracy:** Validating hourly availability does not verify sensor calibration or value quality.

---

## 7. 2024 Annual Historical Data-Quality Pilot

**Script:** `src/ingestion/analyze_duckdb_2024.py`

**Scope:** All 12 monthly 2024 XKDR Parquet partitions (`2024-01` through `2024-12`, `8,784` calendar hours in leap year 2024), queried remotely via DuckDB `httpfs`.

**Processing & Validation:** All 12 partitions (`status=ok`) were processed cleanly. August 2024 full-month valid-hour counts and the `2024-08-24`–`2024-08-30` API baseline matched `100%` with zero discrepancies.

### Observation 7.1 — Station-wise monthly availability (% of calendar hours with valid values)

| Station | Pollutant | 01 | 02 | 03 | 04 | 05 | 06 | 07 | 08 | 09 | 10 | 11 | 12 | Annual Valid Hours |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Vile Parle West (`site_5106`) | PM2.5 | 97.4% | 96.0% | 86.4% | 94.4% | 72.0% | 66.8% | 95.0% | 91.1% | 89.0% | 83.5% | 89.6% | 79.7% | 7,618 / 8,784 (86.73%) |
| Vile Parle West (`site_5106`) | PM10 | 87.1% | 96.0% | 88.8% | 94.9% | 71.2% | 67.8% | 90.5% | 90.3% | 90.7% | 86.4% | 90.7% | 84.3% | 7,599 / 8,784 (86.51%) |
| Chakala–Andheri East (`site_5399`) | PM2.5 | 73.0% | 97.3% | 94.0% | 95.7% | 86.8% | 93.1% | 23.8% | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 4,101 / 8,784 (46.69%) |
| Chakala–Andheri East (`site_5399`) | PM10 | 94.4% | 90.4% | 99.6% | 88.8% | 73.0% | 99.2% | 22.6% | 0.0% | 0.0% | 0.0% | 0.0% | 0.0% | 4,136 / 8,784 (47.09%) |
| Malad West (`site_5102`) | PM2.5 | 89.4% | 82.9% | 88.6% | 82.9% | 85.5% | 82.1% | 74.2% | 86.8% | 82.4% | 87.4% | 92.5% | 87.9% | 7,486 / 8,784 (85.22%) |
| Malad West (`site_5102`) | PM10 | 89.4% | 82.8% | 62.5% | 85.0% | 86.2% | 88.8% | 78.2% | 91.7% | 83.8% | 83.7% | 92.6% | 89.0% | 7,417 / 8,784 (84.44%) |

### Observation 7.2 — Cadence, gaps, and zero-observation months

- **Strictly hourly cadence in 2024:** Across all active station–pollutant–month combinations, `nulls = 0`, `duplicates = 0`, `max_obs_per_hour = 1`, and consecutive timestamp intervals had `min = 60` min and `median = 60` min.
- **Zero-observation months (`status = no_records`):** Chakala–Andheri East (`site_5399`) had zero `PM2.5` and `PM10` records for **five consecutive months** (`2024-08` through `2024-12`), following a drop to `23.8%` / `22.6%` in `2024-07`. (This indicates missing particulate records, not necessarily that the entire station was offline.)
- **Longest single-month missing-hour gaps:**
  - `site_5106`: `108` hours (PM2.5 and PM10)
  - `site_5102`: `40` hours (PM2.5) and `46` hours (PM10)
  - `site_5399`: `744` hours (full-month gaps in `2024-08`, `2024-10`, `2024-12`, and `720` hours in `2024-09`, `2024-11`)
- **Availability vs. accuracy:** These metrics quantify historical data availability only; sensor calibration and value accuracy remain to be evaluated separately.

---

## 8. Full Historical Continuity Analysis (June 2019–November 2026)

**Script:** `src/ingestion/analyze_duckdb_full_history.py`

**Scope:** `90` calendar months (`2019-06` through `2026-11`, `65,760` calendar hours) for `site_5106`, `site_5399`, and `site_5102` (`PM2.5` and `PM10`).

**Partial-Month Export Note:** The XKDR archive was exported at `2026-11-24T06:54:03+00:00` (`2026-11-24 12:24:03 IST`), making `2026-11` a partial month. The `65,760`-hour calendar-window denominator is preserved below for consistency with monthly tables, but it includes `155` post-export hours (`2026-11-24 13:00`–`2026-11-30 23:00`). Up to the export cutoff, the window contains `65,605` hours. **Active-period availability and active-period internal gaps are unaffected by this cutoff.**

**Processing & Validation:** All `90` partitions returned `status=ok` (`failed=0`, `unavailable=0`), yielding `234,645` filtered records (`540` monthly station–pollutant rows). Cross-check against the 2024 annual pilot (`72` rows) passed with zero discrepancies.

### Observation 8.1 — Station–pollutant historical availability summary

| Station | Pollutant | Full-Window (`65,760`h, incl. 155 post-export hrs) | Up-to-Export (`65,605`h) | Confirmed Active Span | Active-Period Availability | Zero-Record Months | Nulls | Duplicates |
|---|---|---:|---:|---|---:|---:|---:|---:|
| Vile Parle West (`site_5106`) | PM2.5 | 64.31% (`42,292`) | 64.46% | `2019-06-03 15:00` – `2025-08-30 02:00` | 77.30% | 19 | 0 | 0 |
| Vile Parle West (`site_5106`) | PM10 | 65.02% (`42,760`) | 65.18% | `2019-06-03 15:00` – `2025-08-30 02:00` | 78.16% | 19 | 0 | 0 |
| Chakala–Andheri East (`site_5399`) | PM2.5 | 58.97% (`38,776`) | 59.11% | `2020-12-08 09:00` – `2026-11-08 23:00` | 74.74% | 27 | 0 | 0 |
| Chakala–Andheri East (`site_5399`) | PM10 | 58.95% (`38,766`) | 59.09% | `2020-12-08 09:00` – `2026-11-08 23:00` | 74.72% | 27 | 0 | 0 |
| Malad West (`site_5102`) | PM2.5 | 60.06% (`39,495`) | 60.20% | `2019-06-03 14:00` – `2025-09-01 00:00` | 72.13% | 18 | 0 | 0 |
| Malad West (`site_5102`) | PM10 | 49.51% (`32,556`) | 49.62% | `2019-06-03 14:00` – `2025-09-01 00:00` | 59.46% | 27 | 0 | 0 |

### Observation 8.2 — Cross-month longest missing-hour gaps

| Station | Pollutant | Full-Window Longest Gap | Active-Period Longest Internal Gap |
|---|---|---|---|
| Vile Parle West (`site_5106`) | PM2.5 | `10,989` hrs (`2025-08-30 03:00` – `2026-11-30 23:00`) | `2,160` hrs (`2025-01-01 00:00` – `2025-03-31 23:00`) |
| Vile Parle West (`site_5106`) | PM10 | `10,989` hrs (`2025-08-30 03:00` – `2026-11-30 23:00`) | `2,160` hrs (`2025-01-01 00:00` – `2025-03-31 23:00`) |
| Chakala–Andheri East (`site_5399`) | PM2.5 | `13,353` hrs (`2019-06-01 00:00` – `2020-12-08 08:00`) | `5,931` hrs (`2024-07-08 13:00` – `2025-03-12 15:00`) |
| Chakala–Andheri East (`site_5399`) | PM10 | `13,353` hrs (`2019-06-01 00:00` – `2020-12-08 08:00`) | `5,943` hrs (`2024-07-08 01:00` – `2025-03-12 15:00`) |
| Malad West (`site_5102`) | PM2.5 | `10,943` hrs (`2025-09-01 01:00` – `2026-11-30 23:00`) | `2,160` hrs (`2025-01-01 00:00` – `2025-03-31 23:00`) |
| Malad West (`site_5102`) | PM10 | `10,943` hrs (`2025-09-01 01:00` – `2026-11-30 23:00`) | `6,745` hrs (`2020-10-25 16:00` – `2021-08-02 16:00`) |

### Observation 8.3 — Cadence and continuity findings

1. **Hourly timestamp resolution, with substantial reporting gaps:** Every active station–pollutant–month had `max_obs_per_hour = 1`, `min_interval_min = 60`, `median_interval_min = 60`, `0` nulls, and `0` duplicate timestamps. This establishes hourly timestamp resolution, not uninterrupted reporting, as all three stations exhibit multi-month gaps.
2. **2025 Q1 zero-record gap (`2025-01`–`2025-03`):** All three stations had zero `PM2.5` and `PM10` records in `2025-01` and `2025-02` (extending through `2025-03` for `site_5106` and `site_5102`, creating a `2,160`-hour internal gap).
3. **Divergent active windows:** `site_5106` and `site_5102` span `2019-06` to `2025-08`/`2025-09`, whereas `site_5399` PM2.5/PM10 starts `2020-12-08` and continues to `2026-11-08` (with an `~8`-month internal gap in `2024-07`–`2025-03`).
4. **Pollutant-specific outage at `site_5102`:** Malad West PM10 experienced a `6,745`-hour (~9.3-month) gap in `2020-10`–`2021-08` while PM2.5 continued reporting.

---

## 9. Measurement Quality & Anomaly Screening (2019–2026)

**Script:** `src/preprocessing/screen_measurement_quality.py`

**Scope:** All `234,645` filtered hourly observations across `site_5106`, `site_5399`, and `site_5102` (`PM2.5` and `PM10`).

### Observation 9.1 — Measurement distributions & invalid/zero counts

| Station | Pollutant | Observations | Nulls | Negatives | Zeros | Min | Median | Mean | P95 | P99 | Max |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Vile Parle West (`site_5106`) | PM2.5 | 42,292 | 0 | 0 | 0 | 0.01 | 28.20 | 42.53 | 115.28 | 167.22 | 985.00 |
| Vile Parle West (`site_5106`) | PM10 | 42,760 | 0 | 0 | 0 | 0.09 | 88.93 | 116.04 | 262.40 | 667.47 | 985.00 |
| Chakala–Andheri East (`site_5399`) | PM2.5 | 38,776 | 0 | 0 | 3 | 0.00 | 37.67 | 50.80 | 135.20 | 193.02 | 947.44 |
| Chakala–Andheri East (`site_5399`) | PM10 | 38,766 | 0 | 0 | 0 | 0.04 | 88.25 | 108.46 | 261.56 | 399.96 | 976.83 |
| Malad West (`site_5102`) | PM2.5 | 39,495 | 0 | 0 | 0 | 0.02 | 26.38 | 35.69 | 91.26 | 120.76 | 301.96 |
| Malad West (`site_5102`) | PM10 | 32,556 | 0 | 0 | 0 | 0.59 | 87.72 | 108.54 | 262.18 | 382.55 | 1000.00 |

- **Confirmed invalid values:** `0` negative values and `0` nulls across all `234,645` observations; only `3` exact `0.0` readings exist (`site_5399` PM2.5).

### Observation 9.2 — Extreme values, 1-hour jumps, and flatlines

- **Statistical extremes & 1-hour jumps (requiring investigation, not automatically invalid):** Every series exhibits right-skewed pollution tails (`>3.0×IQR`: `88`–`719` rows; `robust Z > 3.5`: `511`–`1,757` rows) and abrupt 1-hour jumps (`1h_spikes`: `568`–`1,033`; `1h_drops`: `581`–`1,058`).
- **Sensor-ceiling & stuck-value flatlines (`>= 4h`):**
  - `site_5106` PM2.5: `13` runs `>= 4h`, max `183` hours at `81.0` (`2023-02-03 14:00`–`2023-02-11 04:00`).
  - `site_5106` PM10: `20` runs `>= 4h`, max `34` hours; notably includes repeated `985.0` saturation flatlines (`24h`, `17h`, `13h`, `12h`, `9h`, `5h`) in May–August 2022 (which also inflate `site_5106` PM10 `P99 = 667.47`).
  - `site_5399` PM10: `2` runs `>= 4h`, max `159` hours at `31.63` (`2026-06-07 04:00`–`2026-06-13 18:00`).
  - `site_5102` PM2.5 & PM10: simultaneous flatlines in March 2020 (`101h` at `22.0` PM2.5; `98h` at `142.0` PM10).

### Observation 9.3 — Seasonal and station patterns

- All three stations show a consistent seasonal cycle: **Winter** (`PM2.5` mean `60.88–85.25`, `PM10` `160.41–166.47`) > **Post-Monsoon** (`50.45–62.58`, `121.76–139.12`) > **Pre-Monsoon** (`31.52–49.49`, `115.97–123.37`) > **Monsoon** (`13.85–18.12`, `47.07–70.27`).
- Differences in mean levels across stations (e.g., `site_5399` PM2.5 mean `50.80` vs. `site_5102` `35.69`) reflect local site/meteorological exposure and differing active windows as much as any sensor effects, and cannot be treated as sensor error without co-located reference data.

### Observation 9.4 — Targeted anomaly verification & QA classification

Cross-station and co-pollutant verification (`src/preprocessing/investigate_anomalies.py`) established:

| Case | Station & Pollutant | Pattern | Cross-Station / Co-Pollutant Evidence | Classification | Recommended QA Treatment |
|---|---|---|---|---|---|
| A | `site_5106` PM10 | `167` hrs at `985.0` (`147` in May–Aug 2022, runs up to `24`h) | During `2022-08-15`–`16` `24`h run, `site_5106` PM2.5 was `8.12`–`17.88`, `site_5399` PM10 `7.34`–`12.67`, `site_5102` PM10 `20.47`–`31.77` | Strongly suspicious | Mask from training targets; retain raw with QA flag |
| B | `site_5106` PM2.5 | `183`h flatline at `81.0` (`2023-02-03`–`2023-02-11`) | Co-located PM10 (`179` unique, `83.0`–`422.8`) and both neighbours varied normally | Strongly suspicious | Mask from training targets; retain raw with QA flag |
| C | `site_5399` PM10 | `159`h flatline at `31.63` (`2026-06-07`–`2026-06-13`) | Co-located PM2.5 varied normally (`155` unique, `6.18`–`26.73`); other two stations have no 2026 data | Strongly suspicious | Mask from training targets; retain raw with QA flag |
| D | `site_5102` PM2.5 & PM10 | Simultaneous `101`h (`22.0`) & `98`h (`142.0`) flatlines (Mar 2020) | Both pollutants froze simultaneously while `site_5106` varied normally (`PM2.5` `1.44`–`130.58`, `PM10` `28.06`–`214.94`) | Strongly suspicious | Mask from training targets; retain raw with QA flag |
| E | `site_5399` PM2.5 | `3` exact `0.0` readings (`2026-02-20 08:00`–`09:00`, `2026-03-05 12:00`) | `2026-02-20` pair occurred right before a gap while co-located PM10 was `222.75` / `215.0`; `2026-03-05` occurred when PM10 was `7.0` | Requires further investigation | Retain with QA flag; exclude only if calibration metadata confirms fault |

---

## 10. Historical Weather Validation Pilot (February 2024)

**Script:** `src/ingestion/validate_weather_pilot.py`

**Month Selection:** February 2024 (`2024-02-01` to `2024-02-29`, `696` hours) was selected because it provides the strongest overlapping PM2.5 and PM10 coverage across all three stations (`82.8%`–`97.3%`).

**Dataset Selection:** Open-Meteo `era5` (`0.25°` reanalysis) was selected over `era5_land` after a 1-day probe showed `era5_land` returned `24/24` nulls for wind, precipitation, surface pressure, and cloud cover, whereas `era5` returned `0` nulls across all 7 variables.

### Observation 10.1 — Weather retrieval, grid snapping & quality checks

- All 3 stations returned HTTP `200` (`2.47s`–`3.56s`), `696/696` hourly rows, `0` missing timestamps, `0` duplicate timestamps, `0` nulls, and `0` out-of-bounds physical values.
- **Shared ERA5 grid cell:** `site_5106` (`19.10861, 72.83622`) and `site_5399` (`19.11074, 72.86084`) both snapped to `(19.0, 73.0)`, while `site_5102` (`19.19709, 72.82204`) snapped to `(19.25, 73.0)`. Thus `site_5106` and `site_5399` receive identical `era5` weather values, meaning station-level microclimate differences are not captured.

### Observation 10.2 — Air-quality + weather LEFT JOIN (`2024-02`)

| Station | Pollutant | AQ Rows | Matched Weather Rows | Unmatched AQ Rows | Join Coverage | Missing Weather After Join |
|---|---|---:|---:|---:|---:|---:|
| `site_5106` | PM2.5 | 668 | 668 | 0 | 100.00% | 0 |
| `site_5106` | PM10 | 668 | 668 | 0 | 100.00% | 0 |
| `site_5399` | PM2.5 | 677 | 677 | 0 | 100.00% | 0 |
| `site_5399` | PM10 | 629 | 629 | 0 | 100.00% | 0 |
| `site_5102` | PM2.5 | 577 | 577 | 0 | 100.00% | 0 |
| `site_5102` | PM10 | 576 | 576 | 0 | 100.00% | 0 |

### Observation 10.3 — Forecast backtesting API assessment

- **Recommended for 24h / 48h / 72h backtesting:** Open-Meteo's **Previous Model Runs API** (`_previous_day1`, `_previous_day2`, `_previous_day3` for 24h, 48h, and 72h lead times; archived from ~Jan 2024 for most global models) provides continuous historical forecast series at fixed lead times, preventing data leakage from using realized `ERA5` weather during evaluation.
- **Historical Forecast API** stitches together only the first few hours of each run (best-case short-range weather, not 72h lead time), while **Single Runs API** retrieves individual full-horizon runs by initialization time (archived from ~Mar 2024 for ECMWF IFS).

### Observation 10.4 — February 2024 Previous Model Runs validation (`24h`, `48h`, `72h`)

Tested `src/ingestion/validate_forecast_backtest.py` for `2024-02-01`–`2024-02-29` (`696` hours, `site_5106`, `site_5399`, `site_5102`):

- **Model availability:** `ecmwf_ifs025` returned `0/72` non-null rows in the `2024-02-01`–`2024-02-03` probe and was excluded. Both `gfs_global` and `icon_global` returned **100.0% (`696/696` hours)** non-null coverage across all 3 stations, all 7 variables, and all 3 lead times (`24h`, `48h`, `72h`).
- **Comparison vs. ERA5 (`2024-02` mean MAE across 3 stations):**
  - `icon_global` outperformed `gfs_global` on every continuous variable: `temperature_2m` (`1.22–1.27 °C` vs `2.43–2.57 °C`), `relative_humidity_2m` (`7.92–9.35 %` vs `23.55–24.54 %`), `wind_speed_10m` (`4.15–4.22 km/h` vs `4.52–4.67 km/h`), `wind_direction_10m` (`20.00–21.90 °` vs `22.90–27.54 °`), `surface_pressure` (`0.39–0.58 hPa` vs `0.67–0.79 hPa`).
- **Recommended backtesting model:** **`icon_global`** via the Previous Model Runs API for 2024+ evaluation, while noting two limitations: (1) archived Previous Runs data does not cover `2019–2023`, and (2) the API provides fixed daily lead-time offsets (`_previous_day1/2/3`) rather than explicit per-row `issue_time` timestamps.

---

## 11. Historical ERA5 Weather Ingestion (2019–2026)

**Script:** `src/ingestion/ingest_historical_era5.py`

**Period:** `2019-06-01` through `2026-11-24` (`16` chunks: `2` ERA5 grid cells × `8` yearly chunks)

### Observation 11.1 — Ingestion, completeness & ERA5 lag findings

- **Completion:** `16 / 16` chunks completed with `validation_status = "ok"` on attempt `1` (`0` retries, `0` failed, `0` `review_required`).
- **Total observations:** `131,232` hourly rows (`65,616` per grid cell, `0` missing timestamps, `0` duplicates, `0` out-of-bounds values). All `16` Parquet files passed the 8-point checkpoint and SHA-256 verification.
- **2026 trailing nulls (ERA5 publication lag):** Both grid cells have `0` nulls in `2019–2025` and `469` nulls in `2026` (`67` hours × `7` variables), because the latest non-null ERA5 reading in this retrieval is `2026-11-22 04:00:00 IST` (`2026-11-22 05:00`–`2026-11-24 23:00` are preserved as `NULL`). This does not affect `site_5399`'s 2026 AQ records, which end at `2026-11-08 23:00`.
- **Grid-cell mapping:** `site_5106` and `site_5399` share `grid_19.0_73.0`; `site_5102` maps to `grid_19.25_73.0`.

---

## 12. Archived ICON Global Forecast Ingestion (2024–2026)

**Script:** `src/ingestion/ingest_archive_forecasts.py`

**Scope:** `2024-01-01` through `2026-11-24` (`70` chunks: `2` `icon_global` grid cells × `35` months; `152,496` long-format Parquet rows total = `25,416` valid hours × `3` lead times × `2` cells).

### Observation 12.1 — Completion, lead-time availability & January 2024 onset

- **Completion & verification:** `70 / 70` chunks completed with `validation_status = "ok"` on attempt `1` (`0` retries, `0` failed, `0` `review_required`), and all `70` Parquet files passed the 8-point checkpoint and SHA-256 verification.
- **Overall lead-time completeness (identical on both grid cells, using `temperature_2m`):**
  - `24h` (`previous_day1`): `24,890 / 25,416` (`97.93%`)
  - `48h` (`previous_day2`): `24,943 / 25,416` (`98.14%`)
  - `72h` (`previous_day3`): `24,842 / 25,416` (`97.74%`)
- **January 2024 onset (`2024-01`, `744` valid hours per lead):** `2024-01-01`–`2024-01-03` had `0%` non-null values (`1,512/1,512` nulls in probe). First non-null timestamps occurred at `2024-01-19 17:00` IST (`24h`, `295/744`), `2024-01-20 17:00` IST (`48h`, `271/744`), and `2024-01-21 17:00` IST (`72h`, `247/744`). All `9,933` null cells per grid cell in `2024-01` are preserved as `NULL`.
- **April 2026 partial variable gaps (`2026-04`):** `66/70` chunks had `0` nulls (`2024-02`–`2026-03` and `2026-05`–`2026-11`), while `2026-04` had `693` null cells per grid cell (`77` null hours on subsets of variables/leads, while `wind_speed_10m` and `wind_direction_10m` had `0` nulls).

---

## 13. Open Research Questions

1. Do other Mumbai stations have better hourly coverage?
2. Are missing observations concentrated at particular hours or dates?
3. Are missing patterns shared between PM2.5 and PM10?
4. Are duplicate-looking stations actually separate instruments?
5. Can another source provide recent observations for live monitoring?
6. What minimum data-completeness threshold should ERR require for model training?

---

## 14. AQ–Weather Feature Alignment (Phase 07)

**Script:** `src/features/build_aligned_dataset.py`

### Observation 14.1 — Alignment counts, QA breakdown & join coverage

- **ERA5 historical (`aligned_era5_2019_2026.parquet`):** `234,645 / 234,645` AQ rows (`unique_keys = 234,645`), `100.00%` weather match (`234,645` rows), `0` null weather rows, `weather_models = ['era5']`.
- **QA category breakdown (`234,645` rows):**
  - `plausible_environmental_event`: `223,773` (`95.37%`, primary training eligible)
  - `requires_further_investigation`: `9,909` (`4.22%`, retained with flag, excluded from primary training)
  - `strongly_suspicious`: `963` (`0.41%`, masked from training targets)
  - `confirmed_invalid`: `0`
- **ICON Global backtest (`2024-01-01`+, `75,261` AQ rows per lead):**
  - `24h` (`aligned_icon_lead_24h.parquet`): `75,261` rows (`unique_keys = 75,261`), `75,261` weather matched, `2,491` null `temperature_2m` rows preserved, `68,698` nominal-origin AQ matches.
  - `48h` (`aligned_icon_lead_48h.parquet`): `75,261` rows (`unique_keys = 75,261`), `75,261` weather matched, `2,478` null `temperature_2m` rows preserved, `67,678` nominal-origin AQ matches.
  - `72h` (`aligned_icon_lead_72h.parquet`): `75,261` rows (`unique_keys = 75,261`), `75,261` weather matched, `2,773` null `temperature_2m` rows preserved, `67,022` nominal-origin AQ matches.
- **Limitations:** `site_5106` and `site_5399` share weather grid cells in both `era5` and `icon_global`; `2024-01` pre-onset (`Jan 1–19/21`) and `2026-04` ICON nulls remain `NULL` and must be handled by downstream models without zero-filling.

---

## 15. Feature Engineering Outputs (Phase 08)

**Script:** `src/features/build_features.py`

### Observation 15.1 — Feature dataset counts & null-rate summary

- **Generated `6` isolated feature Parquet files (`39` `feature_cols`, `11` `metadata_cols`, `1` `target_cols`, `4` `qa_cols`):**
  - `era5_historical/features_era5_lead_{24,48,72}h.parquet`: `234,645` rows each (`unique_keys = 234,645`), `0.0%` weather nulls (`ERA5` predictors joined at `origin_timestamp_nominal_ist`).
  - `icon_global_backtest/features_icon_lead_{24,48,72}h.parquet`: `75,261` rows each (`unique_keys = 75,261`), preserving `2024-01` and `2026-04` ICON nulls.
- **Sample AQ predictor null rates (`features_era5_lead_24h.parquet`):** `aq_origin_lag_0h` `12.96%`, `aq_origin_lag_24h` `14.80%`, `aq_origin_lag_168h` `18.41%`, `aq_roll_mean_24h` `2.15%`, `aq_roll_mean_72h` `0.84%`, `aq_roll_mean_168h` `0.51%`.
- **Verification:** `20/20` automated tests (`test_aligned_features.py` + `test_feature_engineering.py`) passed (`2.637s`).

---

## 16. Chronological Dataset Splits (Phase 09)

- **Pipeline:** `src/models/split_datasets.py` splits all six `data/processed/model_features/` datasets chronologically by `valid_timestamp_ist` (inclusive IST calendar dates) into 18 Parquet files under `data/processed/model_splits/` plus `split_manifest.json`.
- **Protocol A (`era5_historical`, identical across `24h`, `48h`, `72h`):**
  - `train` (`2019-06-03`–`2023-12-31`): `159,384` total (`149,929` eligible, `9,455` ineligible), all 3 stations (`site_5102`, `site_5106`, `site_5399`), both pollutants (`PM10`, `PM2.5`).
  - `val` (`2024-01-01`–`2024-12-31`): `38,357` total (`37,511` eligible, `846` ineligible), all 3 stations, both pollutants.
  - `test` (`2025-01-01`–`2026-11-08`): `36,904` total (`36,333` eligible, `571` ineligible), all 3 stations overall, though `site_5102` and `site_5106` end by `2025-09-01` so post-`2025-09-01` test rows are `site_5399` only.
- **Protocol B (`icon_global_backtest`, identical across `24h`, `48h`, `72h`):**
  - `train` (`2024-01-01`–`2024-12-31`): `38,357` total (`37,511` eligible, `846` ineligible), all 3 stations, both pollutants.
  - `val` (`2025-01-01`–`2025-12-31`): `22,784` total (`22,513` eligible, `271` ineligible), all 3 stations (`site_5102`: ends `2025-09-01`; `site_5106`: ends `2025-08-30`).
  - `test` (`2026-01-01`–`2026-11-08`): `14,120` total (`13,820` eligible, `300` ineligible), **`site_5399` only** (both `PM10` and `PM2.5`).
- **QA & Preprocessing Hygiene:** All QA-ineligible rows are retained in the split Parquets (`is_primary_training_eligible` / `is_valid_training_target` preserved) with zero silent drops and no scaler/imputer fitting.
- **Verification:** `23/23` automated tests (`test_aligned_features.py` + `test_feature_engineering.py` + `test_dataset_splits.py`) passed (`7.049s`).

---

## 17. Baseline Forecast Evaluation (Phase 09)

- **Pipeline:** `src/models/baselines.py` + `src/models/evaluate_baselines.py` evaluated all four baselines across 12 `(protocol, horizon, split)` combinations, producing 240 metric rows in `data/processed/baseline_results/baseline_metrics.csv`.
- **ERA5 Historical (`val` = 2024, `test` = 2025–2026):**
  - At `24h`, `origin_persistence` wins all 6 `(station, pollutant)` pairs on `val` (`RMSE` `12.79`–`38.52`, `R²` `0.363`–`0.505`) and 4/6 on `test` (`RMSE` `9.31`–`33.33`), though with lower coverage (`73.07%`–`94.71%`) due to point-in-time AQ gaps at `t_origin`.
  - At `48h` and `72h`, `rolling_mean_168h` dominates (winning 11/12 `val` groups and 11/12 `test` groups) with `94.89%`–`100.0%` coverage and mean `RMSE` `29.42` (`val`) / `21.14` (`test`).
  - `seasonal_diurnal_climatology` achieves `100.0%` coverage (2019–2023 train covers all groups) but suffers from multi-year AQ level drift (mean `R²` `-0.491` `val`, `-0.861` `test`).
- **ICON Global Backtest (`val` = 2025, `test` = 2026):**
  - On `val` (all 3 stations), `rolling_mean_168h` and `origin_persistence` lead at `site_5102`/`site_5106`, while `seasonal_diurnal_climatology` leads `site_5399` at `48h`/`72h` (`RMSE` `33.65` PM10, `14.94` PM2.5) with `78.13%`–`78.28%` coverage because 2024 `train` lacked some `site_5399` `(season_code, hour_ist)` groups.
  - **2026 Test Limitation:** ICON's 2026 `test` split contains **`site_5399` only** (`site_5102` ended `2025-09-01`, `site_5106` ended `2025-08-30`). On `site_5399` in 2026, `origin_persistence` wins `24h` (`RMSE` `34.23` PM10, `12.90` PM2.5; `R²` `0.529` / `0.701`), `rolling_mean_168h` wins `48h` (`RMSE` `36.56` / `14.74`) and `72h` PM2.5 (`RMSE` `15.18`, `R²` `0.606`), and `seasonal_diurnal_climatology` wins `72h` PM10 (`RMSE` `36.86`, `87.38%` coverage).
- **Verification:** `25/25` automated tests (`test_aligned_features.py` + `test_feature_engineering.py` + `test_dataset_splits.py` + `test_baselines.py`) passed (`7.538s`).

---

## 18. First ML Benchmark — HistGradientBoostingRegressor (Phase 09)

- **Pipeline:** `src/models/train_models.py` trained 12 independent `HistGradientBoostingRegressor` models (`61.915s` total) on eligible `train` rows only and evaluated strictly on `val` (`test_split_accessed=False`, `100.0%` prediction coverage).
- **Validation Performance vs. Best Baselines (`36` station-level groups):**
  - **Beats best baseline (`7/36`):**
    - `era5_historical | 24h`: beats `origin_persistence` on `4/6` groups (`site_5102` PM2.5 `14.09` vs `14.51`, `site_5399` PM2.5 `20.96` vs `20.97`, `site_5102` PM10 `36.32` vs `38.52`, `site_5106` PM10 `33.99` vs `35.06`).
    - `era5_historical | 48h`: beats `rolling_mean_168h` on `2/6` groups (`site_5399` PM2.5 `23.15` vs `24.58`, `site_5102` PM10 `41.74` vs `43.52`).
    - `icon_global_backtest | 24h`: beats `origin_persistence` on `1/6` groups (`site_5399` PM10 `30.91` vs `32.36`).
  - **Underperforms best baseline (`29/36`):**
    - `era5_historical`: `site_5106` PM2.5 & `site_5399` PM10 at `24h`, `4/6` groups at `48h`, and all `6/6` groups at `72h` (`RMSE` `+1.34%` to `+14.77%` worse than `rolling_mean_168h` / `origin_persistence`).
    - `icon_global_backtest`: `17/18` groups fail to beat baseline (`5/6` at `24h`, `6/6` at `48h`, `6/6` at `72h`), with negative `R²` on `site_5102` and `site_5106` in 2025 (likely due to single-year 2024 training size, 2025 station regime shift before Aug/Sep 2025 cutoff, and un-tuned `max_iter=300` overfitting).
- **Verification:** `30/30` automated tests (`test_aligned_features.py` + `test_feature_engineering.py` + `test_dataset_splits.py` + `test_baselines.py` + `test_model_training.py`) passed (`4.383s`).

---

## 19. HGBR Validation Diagnostics (Phase 09)

Read-only diagnostic analysis (`docs/hgbr_validation_diagnostics.md`, no test splits accessed) explains why HGBR beat only `7/36` station-level validation baselines:
- **Multi-Year Concentration Decline & Positive Bias:** Observed `PM2.5`/`PM10` fell sharply from training to validation (ERA5 `site_5106` `PM2.5` `44.14 → 26.96` µg/m³; ICON `2024 → 2025` `site_5106` `PM2.5` `26.96 → 12.21` µg/m³, `-54.7%`). HGBR predictions are anchored to higher training target levels, producing systematic positive bias (`+3.15` to `+14.75` in ERA5; `+2.08` to `+24.53` at `site_5102`/`site_5106` in ICON), concentrated in Winter (`season_code=0`) for ERA5 (`+33.21` bias on `72h` PM10).
- **48h/72h Degradation & Permutation Importance:** Error rises monotonically from `24h` to `72h`; while `aq_roll_mean_168h` dominates `72h` permutation importance (`1.279` ERA5, `4.302` ICON), raw `rolling_mean_168h` tracks current-year levels without historical bias. In ICON `72h`, `aq_roll_mean_24h` (`-0.140`), `month` (`-0.113`), and `aq_origin_lag_0h` (`-0.071`) show negative validation permutation importance.
- **Coverage & Missing Origin AQ:** HGBR predicts at `100.0%` coverage vs `78.08%`–`95.23%` for `origin_persistence`; rows with `aq_origin_lag_0h IS NULL` have `+5.0` to `+10.5` µg/m³ higher RMSE (`34.20` vs `26.16` in ERA5 `24h`, `32.41` vs `21.87` in ICON `24h`).

---

## 20. Residual-Target HGBR Benchmark (Phase 09)

- **Pipeline:** `src/models/train_residual_models.py` trained 12 residual-target HGBR models (`aq_value - aq_roll_mean_168h`, `38` numeric predictors + `station_id`, `65.884s` total) on eligible non-null-reference `train` rows and evaluated strictly on `val` (`test_split_accessed=False`).
- **Validation Coverage:** `99.86%`–`100.0%` in ERA5 (`24`–`27` null-reference rows preserved as `NULL`); `96.75%`–`98.84%` in ICON (`264`–`727` null-reference rows preserved as `NULL`). `143` unclipped negative reconstructed predictions occurred across all `full_eligible` validation sets (`4`–`76` per affected group).
- **Matched-Subset Improvement (`36` station-level groups):**
  - **Beats absolute HGBR:** **`28/36`** groups (`13/18` ERA5, `15/18` ICON).
  - **Beats best baseline:** **`20/36`** groups (up from `7/36` for absolute HGBR): `14/18` in ERA5 (`6/6` at `24h`, `5/6` at `48h`, `3/6` at `72h`) and `6/18` in ICON (`2/6` at `24h`, `2/6` at `48h`, `2/6` at `72h`).
  - **Bias & Error Reduction:** ERA5 `ALL` `PM2.5` `mean_bias` dropped from `+4.56 / +5.51 / +5.59` to `+1.69 / +3.44 / +3.96`; ICON `site_5106` `PM2.5` `48h`/`72h` RMSE dropped `-32.67%` and `-27.86%` vs. absolute HGBR.
- **Verification:** `49/49` automated tests passing (`7.355s`).

---

## 21. Temporal Distribution Shift & Generalization Analysis (Phase 09)

Read-only shift analysis (`docs/temporal_distribution_shift_analysis.md`, no test splits accessed) established why generalization degrades across validation periods:
- **Target Decline (`train → val`):** In `era5_historical`, mean concentrations dropped `-10.5%` to `-38.9%` (`PSI` `0.259`–`0.709`, `KS` `0.107`–`0.247`), peaking in Winter (`season_code=0`, up to `-51.6%` at `site_5106` `PM2.5`), while ERA5 weather features stayed stationary (`PSI <= 0.044`).
- **ICON Compound Shift:** In `icon_global_backtest` (`2024 → 2025`), `site_5106` `PM2.5` fell `-54.7%` (`PSI=1.404`, `KS=0.444`) and `PM10` fell `-48.3%` (`PSI=1.508`, `KS=0.451`), compounded by `site_5102`/`site_5106` ending by `2025-09-01` and `site_5399` lacking Post-Monsoon (`season_code=3`) rows in `2024` train—producing large weather/calendar shifts (`month` `PSI=1.609`; `wind_speed_10m` `SMD=+0.820`, `PSI=0.614`; `temperature_2m` `PSI=0.681`).
- **Residual HGBR Impact:** Residual-target HGBR cuts ERA5 `24h` `PM2.5` January bias from `+14.64` to `+4.28` µg/m³ (`RMSE` `21.41 → 16.68`) and outperforms Absolute HGBR on `28/36` matched station groups, though `72h` Winter bias (`+15.01` Jan) persists.

---

## 22. Recency-Weighted & Rolling-Window Residual HGBR (Phase 09)

- **Pipeline:** `src/models/train_recency_residual_models.py` trained `30` `era5_historical` residual HGBR models (`hl_180d`, `hl_365d`, `hl_730d`, `roll_24m`, `roll_36m` across `24h`/`48h`/`72h` × `PM2.5`/`PM10`) in `297.064s` and evaluated strictly on `val` (`test_split_accessed=False`).
- **Matched-Subset Summary (`18` ERA5 station groups per variant):**
  - `hl_730d`: beats residual control `7/18`, abs HGBR `14/18`, best baseline **`15/18`** ($N_{\text{eff}} = 65,733$–$66,351$ `PM2.5`, $59,789$–$60,475$ `PM10`).
  - `hl_365d`: beats residual control `8/18`, abs HGBR `14/18`, best baseline `13/18` ($N_{\text{eff}} = 47,816$–$48,242$ `PM2.5`, $44,131$–$44,588$ `PM10`).
  - `hl_180d`: beats residual control `5/18`, abs HGBR `12/18`, best baseline `10/18` ($N_{\text{eff}} = 26,626$–$26,876$ `PM2.5`, $25,979$–$26,228$ `PM10`).
  - `roll_36m` / `roll_24m`: beat residual control `3/18` / `4/18` and best baseline `11/18` / `9/18`.
- **Horizon & Pollutant Split:** Recency weighting strongly improves **`PM2.5` at `48h` and `72h`** (`hl_180d` cuts `72h` `ALL` `PM2.5` RMSE by **`+7.45%`**, `18.281 → 16.918`, `R²` `0.293 → 0.395`, `mean_bias` `3.96 → 2.04`; `hl_365d` `+5.39%`), whereas unweighted residual HGBR remains best on `PM10` (`24h`–`72h`) and `24h` `PM2.5` (`hl_730d` within `0.8%`–`1.6%`). Rolling windows underperform exponential recency weighting due to sample-size loss.
- **Verification:** `52/52` automated tests passing (`10.203s`).

---

## 23. Residual HGBR Feature Ablation (Phase 09)

- **Pipeline:** `src/models/train_feature_ablation.py` trained `72` residual HGBR ablation models (`6` arms × `2` protocols × `3` horizons × `2` pollutants) in `236.02s` and compared them on `matched_subset` validation rows against the `all_features` residual control (`hist_gradient_boosting_residual`), absolute HGBR, and best baseline (`test_split_accessed=False`).
- **Station-Group Win Counts (`36` groups per arm):**
  - `aq_weather`: beats `all_features` `13/36`, abs HGBR `25/36`, best baseline `20/36`.
  - `aq_only`: beats `all_features` `8/36`, abs HGBR `21/36`, best baseline `17/36`.
  - `aq_temporal`: beats `all_features` `3/36`, abs HGBR `20/36`, best baseline `15/36`.
  - `weather_temporal` / `weather_only` / `temporal_only`: beat `all_features` `6/36`, `6/36`, `9/36`; best baseline `8/36`, `7/36`, `6/36`.
- **Nuanced Group Contributions (Protocol/Horizon/Pollutant Differences):**
  - **`all_features` remains strongest overall on `ALL`-aggregates**, especially in `icon_global_backtest` where it beats every ablation arm across all `6` horizon × pollutant combinations.
  - **AQ-history** is essential at `24h` (`aq_only` beats `weather_only` and `temporal_only` by `~10%`–`12%`), and in **ERA5 `PM2.5` at `48h`/`72h`**, `aq_only` outperforms `all_features` (`16.404` vs `16.953`, `+3.24%` at `48h`; `17.298` vs `18.281`, `+5.38%` at `72h`, reducing `mean_bias` `3.96 → 1.31`), showing that origin-time ERA5 weather + temporal calendar splits add variance/bias to long-horizon ERA5 `PM2.5`.
  - **Forecast weather (`aq_weather` vs `aq_only`)** consistently improves `icon_global_backtest` across all horizons (`24h` `PM10` `33.214 → 32.015`, `72h` `PM10` `39.045 → 37.013`, `72h` `PM2.5` `15.660 → 15.085`), beating `all_features` on `9/18` ICON station groups.
- **Verification:** `54/54` automated tests passing (`6.214s`).

---

## 24. Cross-Experiment Synthesis & Candidate Selection (Phase 09)

Read-only synthesis (`docs/model_selection_analysis.md`, no test splits accessed) across all five modelling families established the pre-test candidate pool:
- **Primary ML Candidate (`res_ctrl`):** `hist_gradient_boosting_residual` is the most consistent ML architecture across `ICON` (`24h`–`72h`, avoiding `abs_hgbr`'s negative-`R²` collapse on `site_5102`/`site_5106`), `ERA5` `PM10` (`24h`–`72h`, `3.4x` lower bias than `abs_hgbr` at `24h`), and `ERA5` `24h` `PM2.5` (`14.901`).
- **Specialized ERA5 `PM2.5` Candidates:** `aq_only` leads `ERA5` `48h` `PM2.5` (`16.404`, `bias=+0.83`), and `hl_180d` leads `ERA5` `72h` `PM2.5` (`16.918`, `+7.45%` over `res_ctrl`).
- **Baseline & ICON Caveat:** `rolling_mean_168h` remains `#1` on `9/12` ICON `site_5102`/`site_5106` validation groups, whereas `abs_hgbr` leads `site_5399` in ICON `2025`—making it essential to retain `res_ctrl`, `abs_hgbr`, and baselines for final `2026` (`site_5399`-only) ICON test evaluation.
- **Pre-Test Audit (`24h` Matched-Persistence Verification):** On exact non-null `origin_persistence` rows, ERA5 `res_ctrl` beats `origin_persistence` (`14.464` vs `15.574` `PM2.5`, `n=16,815`; `33.530` vs `36.239` `PM10`, `n=16,450`), whereas on ICON `24h` `PM2.5` (`n=10,128`, `90.00%` cov) `origin_persistence` (`11.885`) beats both `abs_hgbr` (`12.368`) and `res_ctrl` (`12.641`). All four ML experiment manifests and training scripts were verified `test_split_accessed=False`.

---

## 25. Locked Final Test Evaluation (Phase 09)

- **Pipeline:** `src/models/evaluate_final_test.py` verified SHA-256 checksums for all `30` frozen `.joblib` models (`abs_hgbr`, `res_ctrl`, `hl_180d`, `aq_only`) and evaluated them once on `test.parquet`, writing `18` `test_predictions.parquet` files and `408` metric rows under `data/processed/final_evaluation/`.
- **ERA5 Historical Test (`2025-01-01`–`2026-11-08`, `18,272` `PM2.5` / `18,061` `PM10` eligible):**
  - `PM2.5` (`matched_168h`, `98.02%`–`99.28%` cov): `24h` `abs_hgbr` (`11.991`, `R²=0.723`) and `res_ctrl` (`12.182`, `bias=+1.23`) beat `origin_persistence` (`12.296`); `48h` `res_ctrl` leads (`13.977`, `R²=0.621`); `72h` `aq_only` leads (`15.020`, `R²=0.564`), edging `rolling_mean_168h` (`15.077`) and `res_ctrl` (`15.158`).
  - `PM10` (`matched_168h`, `97.97%`–`99.26%` cov): `abs_hgbr` (`29.332` / `32.679` / `33.988`) and `res_ctrl` (`30.718` / `33.647` / `35.182`, low bias `+0.44`–`+1.40`) both beat all baselines (`rolling_mean_168h` `34.765`–`36.877`).
- **ICON Global Test (`2026-01-01`–`2026-11-08`, `site_5399` ONLY, `7,019` `PM2.5` / `6,801` `PM10` eligible, `100.0%` `matched_168h` cov):**
  - `24h`: `abs_hgbr` (`32.019`) and `res_ctrl` (`33.185`, `bias=-0.52`) beat baselines on `PM10`; on `PM2.5`, `origin_persistence` (`12.901`, `94.23%` cov) edges `abs_hgbr` (`13.020`) and `res_ctrl` (`13.777`).
  - `48h` & `72h`: `rolling_mean_168h` (`PM2.5` `14.738` / `15.185`; `PM10` `36.557` / `36.955`) outperforms both `res_ctrl` and `abs_hgbr` on `2026` `site_5399`.
- **Verification:** `55/55` automated tests passing (`15.412s`).

---

## 26. Post-Test Error Diagnostics (Phase 09)

Read-only diagnostics (`docs/post_test_error_diagnostics.md`) on the locked test predictions established:
- **Why `rolling_mean_168h` beats ICON ML (`2026` `site_5399` only) at `48h`/`72h`:** Errors concentrate in **Winter (`Jan–Feb`)**, where `2026` `PM10` (`128.94` µg/m³) exceeded `2024` training (`107.48`) and caused severe underprediction (`abs_hgbr` `bias=-48.20`, `res_ctrl` `-31.30`), and **September (`month=9`, `PM2.5=4.55`)**, where `abs_hgbr` (`+15.46` bias) and `res_ctrl` (`+10.09` bias) overpredicted vs `rolling_mean_168h` (`5.54` RMSE).
- **Extreme AQ Events (`>= p90`):** Top-10% hours drive `20.1%`–`39.3%` of total SSE with systematic peak underprediction (`bias` `-10.82` to `-71.80`).
- **Missing-Reference Gap Rows:** ERA5 test rows missing `aq_roll_mean_168h` (`0.72%`–`2.03%`) have ~`2x` higher `abs_hgbr` RMSE (`24.04` vs `11.99` on `24h` `PM2.5`; `46.40` vs `29.33` on `24h` `PM10`).

---

## 27. Live AQ Ingestion Smoke Test & XKDR API Investigation (Phase 2)

- **Verified Live API Limitation (`2026-12-08 16:53 IST`):** Running a single manual smoke test (`python -m src.ingestion.live_aq_ingest --lookback-hours 72`) against `https://airquality.xkdr.org/v1/measurements` (`start=2026-12-05`, `end=2026-12-08`) returned `HTTP 500` (`{"error":"internal_error","detail":"Internal Server Error"}`) across bounded retries. `live_aq_ingest.py` recorded the failed run (`response_status="failed"`, `station_coverage_complete=false`, all 3 stations in `missing_stations`) in `data/live/aq_observations.duckdb` without fabricating observations.
- **Root Cause Isolation (`docs/xkdr_live_api_investigation.md`):**
  - `GET /v1/meta` (`200 OK`, `your_tier="full"`) shows `exported_at="2026-11-24T06:54:03+00:00"`, `last_month="2026-11"`, and `year`/`month` hive partitioning.
  - `GET /v1/stations?city=Mumbai` (`200 OK`) shows `last_seen` of `2026-11-08T23:00:00` (`site_5399`), `2025-09-01T00:00:00` (`site_5102`), and `2025-08-30T02:00:00` (`site_5106`).
  - `GET /v1/measurements` for `site_5399` `PM2.5` returned `200 OK` (`X-Row-Count=0`) for `2026-11-20..2026-11-21` (within `last_month`) and `500 Internal Server Error` for `2026-12-05..2026-12-06` (beyond `last_month`). Thus the `HTTP 500` is caused by querying an unpublished `year=2026/month=12` hive partition, and XKDR is currently a batch-exported dataset rather than a real-time hourly feed.

---

## 28. OpenAQ v3 Operational Source Verification (`2026-12-09 IST`)

Read-only verification (`docs/openaq_station_verification.md`) against `https://api.openaq.org/v3` (`X-API-Key` authenticated, `HTTP 200`, `60 req/min` limit) established:
- **Exact Coordinate Matches (`0.000 km`):** All three ERR stations map at `0.000 km` to OpenAQ CPCB locations: `site_5102` (`11611`, Malad West - IITM), `site_5106` (`6987`, Vile Parle West - MPCB), and `site_5399` (`12024`, Chakala-Andheri East - IITM).
- **Sensor Availability & Coverage (`30d` / `7d` hourly in `µg/m³`, `0` nulls, `0` duplicates):**
  - `site_5102` (`PM2.5` `12236426`, `PM10` `12236425`): **Operational** (`86.81%` / `87.64%` 30d; `70.83%` / `69.64%` 7d; newest `2026-12-09 08:30 IST` = `1.63h` old at `10:07 IST`).
  - `site_5399` (`PM2.5` `12442196`, `PM10` `12442195`): **Operational with lag** (`87.08%` / `86.39%` 30d; `74.40%` / `74.40%` 7d; newest `2026-12-08 18:15/20:15 IST` = `15.88h`/`13.88h` old, even though location-level `datetimeLast` showed `08:45 IST`).
  - `site_5106` (`PM2.5` `12235851`, `PM10` `12235850`): **Discontinued/stale** (`datetimeLast` `2026-05-30` / `2026-05-21`; `0.00%` coverage in 7d and 30d).
- **Licensing Gap:** All inspected CPCB OpenAQ locations returned `licenses: null` in API metadata, requiring explicit OpenAQ + CPCB/IITM/MPCB attribution.
- **Operational Adapter Safeguard (`src/ingestion/openaq_live_ingest.py`):** Per-sensor freshness is enforced on actual measurement timestamps (`aq_sensor_freshness`), `site_5106` remains disabled by default, and stale/offline sensor rows are excluded from `aq_observations` (`allow_stale=False`) so lagging feeds cannot masquerade as current observations.
- **End-to-End Live Smoke Test (`2026-12-09 12:57 IST`):** Two consecutive `--lookback-hours 72` runs into `data/live/aq_observations.duckdb` verified live persistence and idempotency: Run 1 (`b3bd4c80e75b4d6d86a14aa60f13b764`, `partial_success`) inserted `94` fresh `site_5102` rows (`47` `PM2.5` + `47` `PM10` through `11:00 IST`, `1.96h` old) while excluding `site_5399` (`stale`, `18.96h`/`16.96h` old, `98` rows logged in 2 rejection records) and skipping disabled `site_5106`. Run 2 (`bcda0feac632467bbd85525759490e46`) updated `94` and inserted `0` (`94/94` unique keys, prior failed XKDR run `5d5c2ec1...` preserved). This confirms end-to-end smoke-test behaviour, not continuous reliability.

---

## 29. Live ICON Global Weather Ingestion Verification (`2026-12-09 IST`)

- **Open-Meteo `icon_global` Operational Endpoint (`https://api.open-meteo.com/v1/forecast`):** Live verification (`2026-12-09 13:03 IST`, run `0cc0c794cc2640a8bd68c32b4f37b312`) confirmed `HTTP 200` across both unique grid cells (`grid_19.125_72.875` and `grid_19.25_72.875`), returning `96` hourly steps (`2026-12-09 00:00` to `2026-12-12 23:00 IST`, `81.94h` forward horizon from fetch) with `0` nulls and `0` OOB values across all 7 required variables (`temperature_2m`, `relative_humidity_2m`, `wind_speed_10m`, `wind_direction_10m`, `precipitation`, `surface_pressure`, `cloud_cover`).
- **Source Limitations:** Open-Meteo `/v1/forecast` does **not** expose an `issue_time` / initialization timestamp (`issue_time_ist` is stored as `NULL`), and coordinates snap slightly (`19.125, 72.875` → `19.118628, 72.845474`). Forecast run identity is anchored by `forecast_run_id` and `fetched_at_ist`, with `CrossRunMixError` guards preventing cross-run feature mixing.

---

## 30. Incremental Live Feature Generation Smoke Test (`2026-12-09 IST`)

- **Live Feature Pipeline (`src/features/live_features.py`):** Running `python -m src.features.live_features --forecast-origin-ist 2026-12-09T14:00:00+05:30` (`feature_run_id=8214631be7ff4b85ad1a8910ef3a8cbd`) against `data/live/aq_observations.duckdb` and `data/live/weather_forecasts.duckdb` (`icon_global_20261209T130340_ist`, fetched `13:03:40 IST`) generated `18` rows in `data/live/live_features.duckdb`:
  - `site_5102` (`PM2.5` & `PM10`, `24h`/`48h`/`72h`): `aq_freshness_status='fresh'`, `aq_roll_count_168h=47`, `aq_roll_mean_168h_available=True`, `aq_history_sufficient=True` (`>= 24h`), `missing_features_count=4` (`aq_origin_lag_0h`, `1h`, `168h`, `aq_origin_diff_24h` absent due to 3h lag to `11:00 IST` and `72h` lookback).
  - `site_5106` (`disabled`) and `site_5399` (`stale`): `aq_roll_count_168h=0`, `aq_roll_mean_168h_available=False`, `missing_features_count=11` (all nullable AQ features preserved as `NULL`).
- **Fetch-Time Leakage Guard Verified:** Running without an explicit post-fetch origin (`13:00:00 IST` < `13:03:40 IST`) raised `LiveFeatureGenerationError`, confirming weather runs fetched after `forecast_origin_ist` are rejected.

---

## 31. Production AQ Forecast Inference Smoke Test (`2026-12-09 IST`)

- **Live Inference (`src/models/live_inference.py`):** Running `python -m src.models.live_inference` (`inference_run_id=58a7b4603c2c4723bb6a710774ef3d5b`, `feature_run_id=8214631be7ff4b85ad1a8910ef3a8cbd`, `forecast_origin_ist=2026-12-09T14:00:00+05:30`) verified SHA-256 checksums for all 12 `icon_global_backtest` models and wrote `18` rows to `data/live/forecasts_serving.duckdb`:
  - `site_5102` (`6` available, `reliability_tier='moderate'` due to `missing_aq_origin_lag_0h` and `partial_168h_window` `47/168`): `PM2.5` `24h=58.24` (`res_ctrl`), `48h/72h=79.15` (`rolling_mean_168h`, shadow `res_ctrl=53.70/62.32`); `PM10` `24h=103.33` (`res_ctrl`), `48h/72h=137.42` (`rolling_mean_168h`, shadow `res_ctrl=114.76/92.95`).
  - `site_5106` (`6` `unavailable`: `aq_station_disabled`, `insufficient_station_history`) and `site_5399` (`6` `unavailable`: `stale_aq_observations`, `insufficient_station_history`).

---

## 32. CPCB AQI Calculation & Observed/Forecast Verification (`2026-12-09 IST`)

- **Official Eligibility vs. 2-Pollutant Scope (`src/aqi/cpcb_aqi.py`):** CPCB NAQI requires `>= 16` valid hourly readings in 24h per pollutant and `>= 3` pollutants (including `PM2.5` or `PM10`) for an official overall AQI. Because ERR covers `PM2.5` and `PM10` only (`<= 2` pollutants), `is_official_cpcb_aqi` remains `False` (`official_aqi=NULL`) and partial indicators are reported separately from point-hour forecast proxies (`aqi_mode="instantaneous_subindex_proxy"`).
- **Live Verification (`as_of=2026-12-09T11:00:00+05:30`):** `site_5102` met the `>= 16h` rule (`22/24` hours for both `PM2.5` and `PM10`), yielding observed `pm_partial_sub_index=190` (`Moderate`, dominant `PM2.5`), while `site_5106` and `site_5399` (`0/24` hours) remained `unavailable`. Forecast point-hour proxies for `site_5102` (`24h=102` `PM10`, `48h/72h=162` `PM2.5`) were persisted separately in `forecast_aqi_proxies`.

---

## 33. Important Data Principles

- Never replace missing pollutant measurements with zero automatically.
- Preserve original station IDs and source information.
- Distinguish observed readings from imputed values.
- Preserve timestamps in IST and handle timezone conversion explicitly.
- Evaluate station-level data quality before model training.
- Never claim forecast accuracy without chronological backtesting.
