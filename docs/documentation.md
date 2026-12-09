
# ERR — Technical Documentation

## 1. Project Overview

ERR is an air-quality intelligence project focused on monitoring air quality across India and forecasting pollutant concentrations for the next 72 hours.

Initial forecasting targets:
- PM2.5
- PM10

The project uses historical air-quality measurements, live observations and weather information to develop forecasting models.

---

## 2. Development Environment

- Language: Python 3.13
- IDE: Visual Studio Code
- Environment: Python virtual environment (`.venv`)
- API: XKDR India Air Quality Database
- HTTP library: Requests
- Environment variable management: python-dotenv

### Dependencies

- requests
- python-dotenv
- duckdb==2.0.1

---

## 3. Data Source: XKDR

Base URL:

`https://airquality.xkdr.org`

Authentication: Bearer token.

### 3.1 Metadata Inspection

Script: `src/ingestion/inspect_xkdr.py`

Endpoint:
`GET /v1/meta`

Purpose:
- Inspect dataset coverage.
- Retrieve export timestamp.
- Inspect measurement count.
- Identify available stations and parameters.
- Verify API access tier and query limits.

### 3.2 Station Inspection

Script: `src/ingestion/inspect_stations.py`

Endpoint:
`GET /v1/stations`

Parameters:
- `city=Mumbai`

Purpose:
- Retrieve Mumbai monitoring stations.
- Inspect station IDs and names.
- Retrieve geographic coordinates.
- Examine first and last recorded observations.
- Identify available pollutants.

### 3.3 Measurement Inspection

Script: `src/ingestion/inspect_measurements.py`

Endpoint:
`GET /v1/measurements`

Query configuration:
- Station: `site_5106`
- Pollutants: PM2.5, PM10
- Start: 2025-08-24
- End: 2025-08-30
- Aggregation: Hourly

Purpose:
- Retrieve historical pollutant measurements.
- Inspect response structure.
- Examine concentration values and units.
- Calculate hourly data completeness.
- Identify missing timestamps.

### 3.4 Data Completeness Method

Expected hourly timestamps are generated for the requested period.

Actual timestamps are extracted from the API response.

Missing timestamps are calculated using set difference:

`Missing = Expected timestamps - Actual timestamps`

Missing observations are classified as:
- Internal gaps: Missing timestamps before or at the last observed timestamp.
- Trailing gaps: Missing timestamps after the last observed timestamp.

Coverage:

`Coverage (%) = (Observed hours / Expected hours) × 100`

### 3.5 Multi-Station Data-Quality Comparison

Script: `src/ingestion/compare_station_quality.py`

Endpoint:
`GET /v1/measurements`

Query configuration:
- Stations (repeated `station` parameter):
  - `site_5106` (Vile Parle West)
  - `site_5399` (Chakala–Andheri East)
  - `site_5102` (Malad West)
- Pollutants (repeated `parameter` parameter): `PM2.5`, `PM10`
- Start: `2025-08-24`
- End: `2025-08-30`
- Aggregation: `hourly`

Metrics computed per station and pollutant:
- Unique observed hourly timestamps vs. expected hourly timestamps (168 hours)
- Duplicate timestamp count (raw records minus unique timestamps, reported without silent removal)
- Total missing timestamps, internal gaps (`<= last_observed`), and trailing gaps (`> last_observed`)
- Coverage percentage
- Average pollutant concentration (`mean` across non-null observations; missing readings are never treated as zero or imputed)
- First and last observed timestamps

Methodology:
- All expected hourly timestamps from `2025-08-24 00:00` through `2025-08-30 23:00` (168 hours) are generated.
- API rows are grouped by `(station_id, parameter_name)` without modifying or imputing missing values.
- Empty station/pollutant combinations are handled gracefully (`0/168`, `0.00%` coverage, `N/A` average concentration and timestamps).

### 3.6 Historical Data-Quality Stability Comparison

Script: `src/ingestion/compare_historical_quality.py`

Endpoint:
`GET /v1/measurements`

Query configuration:
- Stations (repeated `station` parameter):
  - `site_5106` (Vile Parle West)
  - `site_5399` (Chakala–Andheri East)
  - `site_5102` (Malad West)
- Pollutants (repeated `parameter` parameter): `PM2.5`, `PM10`
- Aggregation: `hourly`
- Four seven-day 2024 windows (`168` expected hours per window):
  - Winter: `2024-01-15` to `2024-01-21`
  - Summer / Pre-Monsoon: `2024-04-15` to `2024-04-21`
  - Southwest Monsoon: `2024-08-24` to `2024-08-30`
  - Post-Monsoon: `2024-11-11` to `2024-11-17`

Methodology and metrics:
- Reuses `compare_station_quality.py` configuration, timestamp generation, and per-station/pollutant completeness analysis.
- Evaluates each `(season, station, pollutant)` combination independently (`24` combinations total).
- Verifies that `meta.timezone` reports naive IST for `cpcb_caaqm` rows and checks that parsed timestamps carry no timezone offset (`tzinfo is None`).
- Checks both `X-Truncated` headers and `meta.truncated` to ensure truncated responses are never silently treated as complete.
- Computes expected hours (`168`), raw records, unique timestamps, duplicate timestamps, missing timestamps, internal gaps, trailing gaps, coverage percentage, average concentration from valid numeric `mean` values (without zero-filling or imputation), and first/last observed timestamps.
- Outputs a grouped comparison table and a four-window station coverage summary, keeping data availability distinct from sensor accuracy.

### 3.7 Single-Month DuckDB Remote Parquet Validation

Script: `src/ingestion/validate_duckdb_month.py`

Target file:
`GET /v1/files/v1/measurements/year=2024/month=08/data.parquet`

How remote querying works:
- XKDR's `/v1/files/<key>` endpoint serves Apache Parquet files and supports HTTP `Range` requests (`Accept-Ranges: bytes`).
- DuckDB's `httpfs` extension reads the Parquet file footer first and fetches only the byte ranges required for the projected columns (`station_id`, `parameter_name`, `collected_at`, `value`) and filtered rows, avoiding a full-file download.
- Authentication is configured in DuckDB via `CREATE SECRET` with `TYPE HTTP` and an `Authorization: Bearer <XKDR_API_KEY>` header scoped to `https://airquality.xkdr.org/v1/files/`.

Validation checks performed:
- **Raw timestamp cadence:** Counts raw rows, null values, duplicate timestamps, unique hours, observations per hour (`min`–`max`), and time deltas between consecutive observations (`min`/`median`/`max` minutes) across all `744` hours of August 2024.
- **Boundary-aware gap analysis:** Distinguishes leading missing hours (before `first_observation`), internal missing hours, trailing missing hours (after `last_observation`), and longest consecutive missing-hour streak; empty station/pollutant series are reported explicitly as `EMPTY(744)` without false leading/internal/trailing splits.
- **Baseline reproduction:** Re-aggregates `2024-08-24` to `2024-08-30` (`168` hours) and compares observed hour counts and mean concentrations against the verified `/v1/measurements?agg=hourly` baseline.

### 3.8 2024 Annual Historical Data-Quality Pilot

Script: `src/ingestion/analyze_duckdb_2024.py`

Data source:
- Discovers all 12 monthly 2024 Parquet partitions (`v1/measurements/year=2024/month=01..12/data.parquet`) dynamically via `GET /v1/files`.
- Queries each partition remotely via DuckDB `httpfs` with `Authorization: Bearer <XKDR_API_KEY>` (`CREATE SECRET`), projecting only `station_id`, `parameter_name`, `collected_at`, and `value` for `site_5106`, `site_5399`, and `site_5102` (`PM2.5`, `PM10`).

Methodology and safeguards:
- Verifies `collected_at` timestamps are naive IST (`tzinfo is None`) and filters months using half-open intervals (`start <= ts < end_exclusive`).
- Tracks `raw_records`, `valid_records`, `null_records`, `unique_timestamps`, `duplicate_timestamps`, `unique_raw_hours`, and `unique_valid_hours` separately so `NULL`-only hours are never counted as valid observed hours.
- Checks reporting cadence (`min`/`max` observations per hour and `min`/`median`/`max` consecutive intervals) per month without assuming hourly cadence.
- Classifies each station–pollutant–month as `no_records`, `null_only`, `active_partial`, or `active_complete` (never inferring a full station outage from missing PM2.5/PM10 records, and keeping availability separate from measurement accuracy).
- Reconciles August 2024 (`2024-08`) against `validate_duckdb_month.py` and the `2024-08-24`–`2024-08-30` API baseline.
- Saves reproducible outputs to `data/processed/duckdb_2024_pilot/monthly_metrics_2024.csv` and `data/processed/duckdb_2024_pilot/summary_2024.json`.

### 3.9 Full Historical Continuity Analysis (June 2019–November 2026)

Script: `src/ingestion/analyze_duckdb_full_history.py`

Scope:
- Dynamically verifies all `90` expected calendar months (`2019-06` through `2026-11`, `65,760` calendar hours; note that `2026-11` is a partial month with `exported_at = 2026-11-24T06:54:03+00:00`, leaving `65,605` calendar hours up to export and `155` post-export hours) against `/v1/files`.
- Queries each monthly Parquet partition remotely via DuckDB `httpfs` (`site_5106`, `site_5399`, `site_5102`; `PM2.5`, `PM10`).

Resumability and cross-month methodology:
- Saves per-month checkpoints (`data/processed/duckdb_full_history/checkpoints/<YYYY-MM>.json`) and updates `processing_manifest.json` after every month (`ok`, `failed`, or `unavailable`) so interrupted runs resume cleanly without duplicating rows or silently skipping failures.
- Computes cross-month consecutive missing-hour gaps across the continuous `2019-06-01 00:00`–`2026-11-30 23:00` timeline, reporting both full-window longest gaps and active-period internal longest gaps (`first_observed_hour` to `last_observed_hour`).
- Keeps full-window availability, confirmed active-period availability, zero-record months, and unknown operational status distinct, without treating missing values as zero or equating availability with sensor accuracy.
- Validates the 2024 subset (`72` rows) against `data/processed/duckdb_2024_pilot/monthly_metrics_2024.csv`.
- Saves reproducible outputs under `data/processed/duckdb_full_history/` (`monthly_metrics.csv`, `historical_gaps.csv`, `station_pollutant_summary.csv`, `processing_manifest.json`, `summary.json`).

### 3.10 Measurement Quality & Anomaly Screening

Script: `src/preprocessing/screen_measurement_quality.py`

Input:
- Queries the `88` non-empty monthly partitions identified in `data/processed/duckdb_full_history/processing_manifest.json` via DuckDB `httpfs` (`234,645` rows total) and caches the extracted subset locally at `data/processed/measurement_quality/filtered_measurements_2019_2026.parquet` without modifying raw or ingestion outputs.

Methods and assumptions:
- **Basic distribution screening:** Computes counts (`total`, `null`, `negative`, `zero`, `unique`), mean, median, standard deviation, and `P1/P5/P25/P75/P95/P99` percentiles per station and pollutant.
- **Extreme-value & step-change screening:** Flags `value < 0` as confirmed invalid; computes upper `1.5×IQR` and `3.0×IQR` fences, MAD-based robust Z-scores (`|0.6745 * (x - median) / MAD| > 3.5`), and consecutive 1-hour step spikes/drops (`|delta_1h|` exceeding `max(Q3 + 3×IQR, median + 5×MAD)` of `|delta_1h|`, computed only across adjacent 1-hour timestamps so multi-hour gaps are never treated as 1-hour jumps). Statistical extremity alone is never treated as proof of sensor error.
- **Flatline screening:** Identifies consecutive 1-hour runs of identical values (`>= 2h`), distinguishing ordinary short repeats (`2–3h`) from unusually long flatlines (`>= 4h`).
- **Temporal screening:** Aggregates `count`, `zero_count`, `mean`, `median`, and `P95` by `hour_of_day`, `day_of_week`, `season`, `year`, and `year_month`, keeping missing periods separate from `0.0` readings.
- Saves outputs under `data/processed/measurement_quality/` (`measurement_summary.csv`, `anomaly_flags.csv`, `flatline_summary.csv`, `temporal_summary.csv`, `quality_report.json`) without removing or imputing any values.

### 3.11 Targeted Measurement Anomaly Verification & QA Policy

Script: `src/preprocessing/investigate_anomalies.py`

Input:
- `data/processed/measurement_quality/filtered_measurements_2019_2026.parquet` (read-only).

Methodology:
- Cross-checks five flagged anomaly cases (A–E) against co-located pollutants (`PM2.5` vs. `PM10`) and overlapping neighbouring stations (`site_5106`, `site_5399`, `site_5102`).
- Classifies findings into `Confirmed invalid`, `Strongly suspicious`, `Requires further investigation`, or `Plausible environmental event`, and defines a non-destructive QA policy (`qa_policy.json`) that masks strongly suspicious targets during model training while retaining raw measurements with QA flags.
- Saves `targeted_anomaly_investigation.csv`, `qa_policy.json`, and `investigation_report.md` under `data/processed/measurement_quality/`.

### 3.12 Historical Weather Validation Pilot (Open-Meteo ERA5)

Script: `src/ingestion/validate_weather_pilot.py`

Configuration:
- Provider & Endpoint: Open-Meteo Historical Weather API (`https://archive-api.open-meteo.com/v1/archive`)
- Model: `era5` (selected over `era5_land` because `era5_land` returned nulls for `wind_speed_10m`, `wind_direction_10m`, `precipitation`, `surface_pressure`, and `cloud_cover`, whereas `era5` provides all 7 variables consistently)
- Period: February 2024 (`2024-02-01` to `2024-02-29`, `696` expected hours in leap year 2024)
- Timezone: `Asia/Kolkata` (naive IST, matching XKDR `cpcb_caaqm` timestamps)
- Variables: `temperature_2m` (`°C`), `relative_humidity_2m` (`%`), `wind_speed_10m` (`km/h`), `wind_direction_10m` (`°`), `precipitation` (`mm`), `surface_pressure` (`hPa`), `cloud_cover` (`%`)

Methodology:
- Queries all three stations using their exact XKDR coordinates (`site_5106`, `site_5399`, `site_5102`).
- Validates HTTP status, request latency, expected vs. actual hourly rows, missing/duplicate timestamps, per-variable nulls, physical bounds, and shared grid cells.
- Performs a `LEFT JOIN` from February 2024 air-quality records (`filtered_measurements_2019_2026.parquet`) to historical weather on `(station_id, timestamp_ist)` while preserving QA flags and keeping raw weather separate from aligned features.
- Saves outputs under `data/processed/weather_pilot/` (`weather_historical_2024_02.csv`/`.parquet`, `aq_weather_join_2024_02.parquet`, `station_metadata.csv`, `join_summary.csv`, `validation_report.json`, `processing_manifest.json`).

### 3.13 Historical Forecast Backtesting Feasibility (Previous Model Runs API)

Script: `src/ingestion/validate_forecast_backtest.py`

Configuration:
- Endpoint: `https://previous-runs-api.open-meteo.com/v1/forecast`
- Period: February 2024 (`2024-02-01` to `2024-02-29`, `696` hours, `timezone=Asia/Kolkata`)
- Lead-time offsets: `_previous_day1` (`24h`), `_previous_day2` (`48h`), `_previous_day3` (`72h`) across all 7 weather variables.
- Models tested independently (never mixed): `gfs_global`, `icon_global` (after a 3-day probe showed `ecmwf_ifs025` had `0/72` non-null values in early Feb 2024).

Outputs saved under `data/processed/weather_backtest_pilot/`:
- `backtest_station_metadata.csv`, `backtest_coverage.csv`, `backtest_vs_era5.csv`, `backtest_manifest.json`.

### 3.14 Historical ERA5 Weather Ingestion

Script: `src/ingestion/ingest_historical_era5.py`

Tests: `tests/test_historical_era5_ingestion.py` (`unittest`, 9 mocked/edge-case tests)

Architecture & scope:
- **Period & cutoff:** `2019-06-01` through `2026-11-24` (`8` yearly chunks per grid cell, `65,616` hours/cell), preserving `aq_export_cutoff_ist = "2026-11-24 12:24:03"` in the manifest so future AQ–weather alignment never assumes 24 hours of AQ data on `2026-11-24`.
- **Grid-cell deduplication:** Maps the 3 Mumbai stations to 2 unique ERA5 cells (`grid_19.0_73.0` for `site_5106` & `site_5399`; `grid_19.25_73.0` for `site_5102`), storing `station_grid_mapping.csv` separately (`16` total API requests instead of `24`).
- **Storage layout:** Immutable raw Parquet files under `data/raw/weather_historical/era5/<grid_id>/<YYYY>.parquet` (13 columns: `timestamp_ist`, `grid_id`, `grid_lat`, `grid_lon`, 7 weather variables, `model`, `source`) and metadata/reports under `data/processed/weather_historical/manifests/` and `validation/`.
- **Retry, atomic write & 8-point checkpointing:** Bounded retries (`MAX_RETRIES=4`, `timeout=45s`), atomic temp-file writes (`os.replace`), and an 8-point verification check (manifest `ok`, file existence, DuckDB readability, schema match, row count, `MIN`/`MAX` timestamps, `grid_id`/`model` match, SHA-256 checksum) before skipping any chunk.
- **Validation policy:** Fails on missing/duplicate timestamps, wrong timezone (`!= Asia/Kolkata` / `19800`), or mismatched array lengths; preserves nulls without zero-filling; flags out-of-range values as `review_required` (non-zero exit).

### 3.15 Archived Forecast Ingestion (ICON Global)

Script: `src/ingestion/ingest_archive_forecasts.py`

Tests: `tests/test_archived_forecast_ingestion.py` (`unittest`, 7 mocked/edge-case tests)

Architecture & scope:
- **Endpoint & model:** Open-Meteo Previous Model Runs API (`https://previous-runs-api.open-meteo.com/v1/forecast`), `models=icon_global`, `timezone=Asia/Kolkata` (naive IST valid timestamps; exact `issue_time` is not exposed by the endpoint and is not invented).
- **Period & chunking:** `2024-01-01` through `2026-11-24` (`35` monthly chunks × `2` deduplicated `icon_global` grid cells = `70` chunks; `grid_19.125_72.875` for `site_5106` & `site_5399`, `grid_19.25_72.875` for `site_5102`).
- **Long-format Parquet storage:** `data/raw/weather_forecasts_archive/icon_global/<grid_id>/<YYYY-MM>.parquet` (`15` columns, storing `3` rows per `valid_timestamp_ist` for `lead_hours_nominal` in `{24, 48, 72}` mapped from `_previous_day1/2/3`), with `station_grid_mapping.csv` stored separately and manifests/reports under `data/processed/weather_forecasts_archive/`.
- **Validation & checkpointing:** Reuses atomic writes, bounded retries, SHA-256 checksums, and 8-point checkpoint verification; fails chunks on structural/timezone/timestamp errors, preserves null forecast values without zero-filling, and flags out-of-range values as `review_required`.

### 3.16 AQ–Weather Feature Alignment

Script: `src/features/build_aligned_dataset.py`

Tests: `tests/test_aligned_features.py` (`unittest`, 5 tests)

Outputs under `data/processed/aligned_features/`:
- `era5_historical/aligned_era5_2019_2026.parquet` (1-to-1 with eligible AQ rows, `2019-06`–`2026-11`)
- `icon_global_backtest/aligned_icon_lead_24h.parquet`, `aligned_icon_lead_48h.parquet`, `aligned_icon_lead_72h.parquet` (`2024-01`–`2026-11`, isolated by nominal lead horizon)
- `alignment_manifest.json` (row counts, join coverage, QA counts, SHA-256 checksums)

Alignment & QA rules:
- Enforces `collected_at <= TIMESTAMP '2026-11-24 12:24:03'` (XKDR export cutoff).
- Applies `qa_policy.json` non-destructively using `flatline_summary.csv`, `anomaly_flags.csv`, and `measurement_summary.csv` without inventing new thresholds or deleting raw measurements (`is_training_target_valid` masks `confirmed_invalid` and `strongly_suspicious`; `is_primary_training_eligible` additionally excludes `requires_further_investigation`).
- Strictly separates `era5` historical alignment from `icon_global` backtesting outputs and attaches nominal-origin AQ context (`origin_timestamp_nominal_ist = valid_timestamp_ist - lead_hours_nominal`), explicitly labeled nominal rather than actual forecast issuance time.

### 3.17 Feature Engineering (Phase 08)

Modules (`src/features/`):
- `temporal.py` — `11` naive IST calendar and cyclical features (`hour_ist`, `day_of_week`, `is_weekend`, `month`, `season_code`, `hour_sin`/`cos`, `dow_sin`/`cos`, `month_sin`/`cos`).
- `air_quality.py` — `14` elapsed-time AQ lag (`0h`, `1h`, `24h`, `48h`, `168h` from `t_origin = valid_timestamp_ist - H hours`), rolling (`24h`/`72h`/`168h` mean, std, count), and `24h` diff predictors, partitioned by `(station_id, parameter_name)` and restricted to `is_training_target_valid = TRUE AND is_primary_training_eligible = TRUE`.
- `weather.py` — `7` raw weather variables + `7` derived features (`wind_u`, `wind_v`, Magnus `dew_point_approx_c`, `vpd_hpa`, `pressure_tendency_3h`, `temp_change_3h`, and complete-6h `precip_roll_sum_6h`), preserving `NULL`s.
- `build_features.py` — Builds `6` separated Parquet datasets (`era5_historical/features_era5_lead_{24,48,72}h.parquet` and `icon_global_backtest/features_icon_lead_{24,48,72}h.parquet`) and `feature_manifest.json` under `data/processed/model_features/`.
  - **ERA5 rule:** ERA5 weather predictors are joined strictly at `origin_timestamp_nominal_ist` (`t - H`), never at `valid_timestamp_ist`.
  - **ICON rule:** ICON weather predictors use only the archived forecast for `valid_timestamp_ist` at matching `lead_hours_nominal = H`.

Tests: `tests/test_feature_engineering.py` (`unittest`, 10 test methods covering all 12 required verification areas).

### 3.18 Chronological Dataset Splitting (Phase 09)

Leakage-safe chronological dataset splitting is implemented in `src/models/split_datasets.py` and writes 18 Parquet split files plus `data/processed/model_splits/split_manifest.json` from the six `data/processed/model_features/` datasets using DuckDB.

- **Splitting Rule:** Inclusive IST calendar boundaries on `valid_timestamp_ist`; no random sampling or shuffling; all QA rows (both eligible and ineligible) are preserved in place without silent drops, scaler fitting, or imputation.
- **Protocol A (`era5_historical` — `24h`, `48h`, `72h`):**
  - `train`: `2019-06-03` through `2023-12-31` (`159,384` total rows; `149,929` eligible; `9,455` ineligible)
  - `val`: `2024-01-01` through `2024-12-31` (`38,357` total rows; `37,511` eligible; `846` ineligible)
  - `test`: `2025-01-01` through `2026-11-08` (`36,904` total rows; `36,333` eligible; `571` ineligible; actual min timestamp `2025-03-12 16:00:00`)
- **Protocol B (`icon_global_backtest` — `24h`, `48h`, `72h`):**
  - `train`: `2024-01-01` through `2024-12-31` (`38,357` total rows; `37,511` eligible; `846` ineligible)
  - `val`: `2025-01-01` through `2025-12-31` (`22,784` total rows; `22,513` eligible; `271` ineligible)
  - `test`: `2026-01-01` through `2026-11-08` (`14,120` total rows; `13,820` eligible; `300` ineligible; `site_5399` only)
- **Outputs & Manifest:** `data/processed/model_splits/{era5_historical,icon_global_backtest}/lead_{24,48,72}h/{train,val,test}.parquet` and `split_manifest.json` (boundaries, source paths/row counts, total/eligible/ineligible counts, min/max IST timestamps, station and pollutant breakdowns, and SHA-256 checksums).
- **Tests:** `tests/test_dataset_splits.py` (`unittest`, 3 test methods verifying exact row accounting and SHA-256 checksums, strict chronological non-overlap, expected eligible counts, and ERA5/ICON model isolation).

### 3.19 Baseline Forecast Evaluation (Phase 09)

Four non-ML baseline forecasters are implemented in `src/models/baselines.py` and evaluated in `src/models/evaluate_baselines.py`:

- **Baselines:**
  - `origin_persistence`: `prediction = aq_origin_lag_0h`
  - `rolling_mean_24h`: `prediction = aq_roll_mean_24h`
  - `rolling_mean_168h`: `prediction = aq_roll_mean_168h`
  - `seasonal_diurnal_climatology`: mean `aq_value` fit on eligible `train` rows only, grouped strictly by `(station_id, parameter_name, season_code, hour_ist)` with `NULL` preserved when a group is absent (no cross-group fallback).
- **Evaluation Rules:** Evaluated separately across `era5_historical` and `icon_global_backtest`, horizons (`24h`, `48h`, `72h`), `val` and `test` splits, `station_id`, and `parameter_name` (`PM2.5`, `PM10`) on rows where `is_training_target_valid = TRUE AND is_primary_training_eligible = TRUE`. Metrics (`mae`, `rmse`, `r2`, `total_eligible_targets`, `non_null_predictions`, `coverage_pct`) exclude `NULL` predictions from error calculations without zero-filling and return `r2 = NULL` when `non_null_predictions < 2` or target variance is zero.
- **Outputs:** `data/processed/baseline_results/predictions/{protocol}/lead_{24,48,72}h/{val,test}_predictions.parquet` (12 files), `baseline_metrics.csv` (240 rows), and `baseline_manifest.json` (SHA-256 checksums and best baseline per group).
- **Tests:** `tests/test_baselines.py` (`unittest`, 2 test methods covering synthetic unit verification and output manifest/uniqueness/isolation checks; 25/25 suite total).

### 3.20 First ML Benchmark — HistGradientBoostingRegressor (Phase 09)

The first machine-learning benchmark is implemented in `src/models/model_utils.py` and `src/models/train_models.py`, training 12 independent `sklearn.ensemble.HistGradientBoostingRegressor` models (2 protocols × 3 horizons × 2 pollutants) using `scikit-learn 1.9.1`, `numpy 2.5.5`, `scipy 1.18.1`, `joblib 1.6.0`, and `duckdb 2.0.1` on Python `3.13.14`.

- **Predictors & Leakage Guards:** Uses the 39 declared numeric features from `feature_manifest.json` plus `station_id` encoded deterministically on training data only (`fit_station_mapping` + native `categorical_features=[39]`, raising `ValueError` on unknown stations). Forbidden target, QA, timestamp, and identifier columns are explicitly blocked. Missing feature values remain `NaN` (no imputers or scalers).
- **Training & Hyperparameters:** Fit strictly on eligible `train` rows (`is_training_target_valid = TRUE AND is_primary_training_eligible = TRUE`) with fixed configuration: `max_iter=300`, `learning_rate=0.05`, `max_leaf_nodes=31`, `min_samples_leaf=50`, `l2_regularization=1.0`, `early_stopping=False`, `random_state=42`. Total training duration: `61.915s`.
- **Validation-Only Outputs:** Saved under `data/processed/ml_experiments/hist_gradient_boosting/` (`12` `.joblib` models, `6` `val_predictions.parquet` files, `val_metrics.csv`, and `experiment_manifest.json` with `test_split_accessed=False`).
- **Tests:** `tests/test_model_training.py` (`unittest`, 5 test methods; `30/30` full suite passing).

### 3.21 Residual-Target ML Benchmark — HistGradientBoostingRegressor (Phase 09)

Implemented in `src/models/train_residual_models.py` without modifying `train_models.py` or existing artifacts:

- **Target & Reconstruction:** `residual_target = aq_value - aq_roll_mean_168h`; `prediction = predicted_residual + aq_roll_mean_168h` (unclipped, preserving `NULL` wherever `aq_roll_mean_168h` is `NULL`).
- **Predictors:** The `38` declared numeric features excluding `aq_roll_mean_168h`, plus train-fitted `station_id` (`categorical_features=[38]`).
- **Training & Evaluation:** `12` independent `HistGradientBoostingRegressor` models (same fixed hyperparameters) fit on eligible `train` rows with non-null `aq_roll_mean_168h` (`65.884s` total), evaluated strictly on `val` (`test_split_accessed=False`) across both `full_eligible` and `matched_subset` scopes.
- **Outputs:** `data/processed/ml_experiments/hist_gradient_boosting_residual/` (`12` `.joblib` models, `6` `val_predictions.parquet` files, `val_metrics.csv`, `experiment_manifest.json`).
- **Tests:** `tests/test_residual_model_training.py` (`unittest`, 3 test methods; `49/49` full suite passing).

### 3.22 Recency-Weighted & Rolling-Window Residual HGBR (Phase 09)

Implemented in `src/models/train_recency_residual_models.py` for `era5_historical` (`24h`, `48h`, `72h` × `PM2.5`, `PM10`):

- **Variants (`30` models total):** Exponential recency decay (`hl_180d`, `hl_365d`, `hl_730d`, normalized `mean(weights) = 1.0`, fit strictly on training timestamps) and rolling training windows (`roll_24m` from `2022-01-01`, `roll_36m` from `2021-01-01`, with strict `>= 500` rows per station-season coverage checks).
- **Controls:** Same `38` numeric predictors + `station_id` (`categorical_features=[38]`), same residual target (`aq_value - aq_roll_mean_168h`), same fixed HGBR hyperparameters, evaluated strictly on `val` (`test_split_accessed=False`, `297.064s` total training duration).
- **Outputs:** `data/processed/ml_experiments/hist_gradient_boosting_residual_recency/` (`30` `.joblib` models, `15` `val_predictions.parquet` files, `val_metrics.csv`, `experiment_manifest.json`).
- **Tests:** `tests/test_recency_weighted_training.py` (`unittest`, 3 test methods; `52/52` full suite passing).

### 3.23 Residual HGBR Feature Ablation (Phase 09)

Implemented in `src/models/train_feature_ablation.py` following `docs/feature_ablation_experiment_plan.md`:

- **Ablation Arms (`6` new arms × `12` = `72` models, `236.02s`):** `aq_only` (`13` numeric), `weather_only` (`14`), `temporal_only` (`11`), `aq_weather` (`27`), `aq_temporal` (`24`), and `weather_temporal` (`25`), each with train-fitted `station_id` (`categorical_features=[len(arm_cols)]` derived dynamically). Reuses `hist_gradient_boosting_residual` (`all_features`, `38` numeric) as control without retraining.
- **Controls & Evaluation:** Same residual target (`aq_value - aq_roll_mean_168h`), `aq_roll_mean_168h` excluded from predictors, fixed HGBR hyperparameters, evaluated strictly on `val` (`test_split_accessed=False`) across `full_eligible` and `matched_subset` scopes.
- **Outputs:** `data/processed/ml_experiments/hist_gradient_boosting_residual_ablation/` (`72` `.joblib` models, `36` `val_predictions.parquet` files, `val_metrics.csv`, `experiment_manifest.json`).
- **Tests:** `tests/test_feature_ablation.py` (`unittest`, 2 test methods; `54/54` full suite passing).

### 3.24 Locked Final Test Evaluation (Phase 09)

Implemented in `src/models/evaluate_final_test.py` and evaluated once on the reserved `test.parquet` splits without retraining or tuning:

- **Frozen Candidate Pool (`30` verified `.joblib` artifacts):** `abs_hgbr` (`12` models), `res_ctrl` (`12` models), `hl_180d` (`3` `era5_historical` `PM2.5` models), and `aq_only` (`3` `era5_historical` `PM2.5` models), compared against the four existing `baseline_results` test baselines.
- **Safeguards:** Verified every `.joblib` SHA-256 checksum against its training manifest prior to inference; preserved `NULL` predictions where `aq_roll_mean_168h` is `NULL` and preserved unclipped negative predictions.
- **Outputs:** `data/processed/final_evaluation/` (`18` `test_predictions.parquet` files, `final_test_metrics.csv` with `408` rows across `full_eligible` and `matched_168h`, and `final_evaluation_manifest.json`).
- **Tests:** `tests/test_final_evaluation.py` (`unittest`, 1 comprehensive integrity test; `55/55` full suite passing).

### 3.25 Production Configuration & Source Contracts (Phase 10A)

Implemented centralized operational configuration and typed data-source contracts in isolation from historical research pipelines:

- **Structured Config (`config/` & `src/config.py`):**
  - `config/settings.json`: Operational environment (`app_env`), `Asia/Kolkata` timezone, XKDR AQ source settings (`ug/m3`, `PM2.5`/`PM10`), Open-Meteo `icon_global` weather settings (7 variables, `[24, 48, 72]` nominal leads), live DuckDB paths (`data/live/`), QA policy path, freshness thresholds (`aq_stale_after_hours`, `aq_offline_after_hours`, `weather_stale_after_hours`, `min_station_history_hours`), and logging settings.
  - `config/stations.json`: Registry for `site_5106`, `site_5399`, and `site_5102` with exact coordinates and deduplicated `icon_global` (`grid_19.125_72.875`, `grid_19.25_72.875`) and `era5` (`grid_19.0_73.0`) grid mappings.
  - `config/routing_policy.json`: Verified production routing matrix (`protocol x horizon x pollutant`) encoding `res_ctrl` vs `rolling_mean_168h` primary/fallback models and reliability downgrade tiers (`high`, `moderate`, `low`, `unavailable`), matching `docs/production_architecture_gap_analysis.md`.
  - `src/config.py`: `load_app_config()` validates config schemas, `Asia/Kolkata` timezone, freshness bounds, station mappings, routing policies, and `XKDR_API_KEY` (via environment / `.env`, rejecting missing or placeholder keys when `require_secrets=True`) via `ConfigValidationError`.
- **Typed Source Contracts (`src/contracts.py`):**
  - `parse_ist_timestamp()` and `format_ist_timestamp()`: Enforces `Asia/Kolkata` (`+05:30`) timezone semantics, converts aware timestamps (e.g., UTC) to IST, and rejects ambiguous naive timestamps unless `assume_ist=True` (with Windows fixed-offset `+05:30` fallback when `tzdata` is absent).
  - `AQObservationRecord`, `WeatherForecastRecord`, and `PredictionRecord`: Enforce parameter/unit/horizon/QA/reliability invariants, preserve raw values and `None` without zero-filling, track `missing_variables`, and carry full forecast-run and prediction provenance (`forecast_run_id`, `model_id`, `model_version`, `source_weather_run_id`, `aq_roll_mean_168h_available`, `fallback_used`, `reliability_tier`, `reliability_reasons`) with `.to_dict()` / `.from_dict()` round-trip serialization.
- **Tests:** `tests/test_config_and_contracts.py` (`unittest`, 13 test methods; `68/68` full suite passing).

### 3.26 Live Air Quality Ingestion (Phase 10B / Phase 2)

Implemented operational hourly AQ ingestion from the XKDR `/v1/measurements` endpoint into DuckDB in `src/ingestion/live_aq_ingest.py`:

- **API Retrieval & Resilience:** Queries configured stations (`site_5102`, `site_5106`, `site_5399`) and pollutants (`PM2.5`, `PM10`) with `agg=hourly`, `format=json`, IST date bounds, and Bearer token from `XKDR_API_KEY`. Retries transient HTTP `429`/`5xx` and network errors with exponential backoff (respecting `Retry-After`), fails fast on non-retryable `4xx` responses, and splits batched requests (per-station, then half-window) when `X-Truncated: true`.
- **Contract Validation & Rejection Traceability:** Validates every row against `AQObservationRecord` (`src/contracts.py`), enforcing IST (`+05:30`) timestamps, `ug/m3` units, known stations, and `PM2.5`/`PM10` parameters while preserving `None` as `NULL` without zero-filling or interpolation. Invalid rows are persisted in `aq_ingestion_rejections` with `rejection_reason` and `raw_payload_json`.
- **Operational DuckDB Storage (`data/live/aq_observations.duckdb`):** Single-writer transaction-safe upserts (`BEGIN TRANSACTION` / `COMMIT` / `ROLLBACK`) across `schema_metadata` (`schema_version=1`), `aq_observations` (keyed deterministically on `station_id|parameter_name|valid_timestamp_ist`), `aq_ingestion_rejections`, and `aq_ingestion_runs` (tracking `response_status`, `station_coverage_complete`, `missing_stations`, `records_received/accepted/rejected/inserted/updated/deduplicated`, `truncated`, and `error_message`).
- **Tests & Smoke Test:** `tests/test_live_aq_ingestion.py` (`unittest`, 9 mocked test methods; `77/77` full suite passing). Live manual smoke test (`python -m src.ingestion.live_aq_ingest --lookback-hours 72`) confirmed end-to-end error handling and run logging when XKDR `/v1/measurements` returned `HTTP 500`.

### 3.27 OpenAQ v3 Live AQ Ingestion Adapter (Phase 10B / Phase 2B)

Implemented the verified OpenAQ v3 hourly ingestion adapter in `src/ingestion/openaq_live_ingest.py`, integrated with `config/`, `src/config.py`, `src/contracts.py`, and `data/live/aq_observations.duckdb`:

- **Pinned Station & Sensor Registry (`config/stations.json`, `config/settings.json`):**
  - `site_5102` (`11611`): `enabled=true`, `PM2.5=12236426`, `PM10=12236425`.
  - `site_5399` (`12024`): `enabled=true`, `PM2.5=12442196`, `PM10=12442195`.
  - `site_5106` (`6987`): `enabled=false` (`discontinued_stale_since_may_2026`), `PM2.5=12235851`, `PM10=12235850`.
  - Dynamic sensor discovery/substitution is disabled; `OPENAQ_API_KEY` is read from `.env` and sent via `X-API-Key` without logging.
- **Hourly Ingestion, Validation & Provenance:** Queries `GET /v3/sensors/{sensor_id}/measurements/hourly` with pagination (`limit=1000`), `429`/`5xx` exponential backoff retries, and fail-fast on `400`/`401`/`403`/`404`/`422`. Normalizes `µg/m³` -> `ug/m3` and `pm25`/`pm10` -> `PM2.5`/`PM10`, converts UTC/offset timestamps to `Asia/Kolkata` (`+05:30`), preserves `None` as `NULL`, and stores provenance (`source_location_id`, `source_sensor_id`, `source_timestamp_raw`, `source_owner`, `source_provider`, `license_status`) in `aq_observations`.
- **Per-Sensor Freshness & Routing Safeguards:** Evaluates `fresh` (`<= aq_stale_after_hours`), `stale` (`<= aq_offline_after_hours`), `offline`, and `disabled` from actual retrieved measurement timestamps (not location-level `datetimeLast`) into `aq_sensor_freshness`. Stale/offline sensor batches are excluded from `aq_observations` by default (`allow_stale=False`) and logged in `aq_ingestion_rejections`, preserving downstream `missing_168h_reference` and stale-data routing safeguards.
- **Licensing Metadata:** Preserves `license_status="unresolved_null_in_api_metadata"` and explicit `attribution_required` (`OpenAQ`, `CPCB`, `IITM`/`MPCB`) without claiming unrestricted redistribution.
- **Tests:** `tests/test_openaq_live_ingestion.py` (`unittest`, 9 test methods; `86/86` full suite passing).
- **End-to-End Live Smoke Test (`2026-12-09 12:57 IST`):** Executed `python -m src.ingestion.openaq_live_ingest --lookback-hours 72` twice against the live OpenAQ v3 API (`data/live/aq_observations.duckdb`). Run 1 (`b3bd4c80e75b4d6d86a14aa60f13b764`) persisted `94` fresh `site_5102` rows (`47` `PM2.5`, `47` `PM10`, `1.96h` old, `ug/m3`, IST `+05:30`), excluded `site_5399` as `stale` (`18.96h` `PM2.5`, `16.96h` `PM10`), and kept `site_5106` `disabled`. Run 2 (`bcda0feac632467bbd85525759490e46`) verified idempotency (`0` inserted, `94` updated, `94` distinct keys). Note: this verifies a single end-to-end smoke test, not continuous unattended operation.

### 3.28 Live ICON Global Weather Ingestion (Phase 10C / Phase 3)

Implemented operational weather forecast ingestion from Open-Meteo (`https://api.open-meteo.com/v1/forecast`, `models=icon_global`, `forecast_days=4`, `timezone=Asia/Kolkata`) in `src/ingestion/live_weather_ingest.py`:

- **Unique Grid Deduplication:** Deduplicates the 3 Mumbai stations onto 2 unique `icon_global` grid cells (`grid_19.125_72.875` shared by `site_5106` and `site_5399`; `grid_19.25_72.875` for `site_5102`), fetching once per unique grid cell and storing station-to-grid mappings in `weather_grid_mappings`.
- **Forecast Run Identity & Cross-Run Isolation:** Anchors each fetch with `fetched_at_ist` and `forecast_run_id` (`icon_global_<YYYYMMDDTHHMMSS>_ist`), stores `issue_time_ist = NULL` explicitly (since Open-Meteo `/v1/forecast` does not expose model initialization timestamps), and enforces single-run queries (`query_single_run_grid_series()`, `assert_single_forecast_run()` raising `CrossRunMixError`).
- **Validation & DuckDB Storage (`data/live/weather_forecasts.duckdb`):** Validates `timezone=Asia/Kolkata` (`utc_offset_seconds=19800`), expected hourly units (`°C`, `%`, `km/h`, `°`, `mm`, `hPa`), all 7 weather variables, and physical bounds (`PHYSICAL_BOUNDS`), preserving `None` as `NULL` without zero-filling. Tracks `weather_grid_availability` and `weather_ingestion_runs`, marking incomplete runs (`<96h` or missing variables/grids) as `partial_success` or `failed`. Isolated from historical ERA5 and archived ICON datasets.
- **Tests & Smoke Test:** `tests/test_live_weather_ingestion.py` (`unittest`, 6 test methods; `92/92` full suite passing). Live smoke test (`python -m src.ingestion.live_weather_ingest`, run `0cc0c794cc2640a8bd68c32b4f37b312`) succeeded across both unique grids (`192` rows, `96h` per grid through `2026-12-12T23:00:00+05:30`, `81.94h` horizon from fetch, `0` missing/OOB cells).

### 3.29 Incremental Live Feature Generation (Phase 10D / Phase 5)

Implemented incremental live feature generation in `src/features/live_features.py`, reading read-only from `data/live/aq_observations.duckdb` and `data/live/weather_forecasts.duckdb` and writing idempotently into isolated `data/live/live_features.duckdb`:

- **Reused Feature Definitions:** Uses `load_declared_feature_cols()` (`data/processed/model_features/feature_manifest.json`, 39 declared numeric/boolean predictors), `temporal_select_sql()` (`src/features/temporal.py`, 11 temporal/cyclical features), `build_weather_features_cte()` (`src/features/weather.py`, 7 raw + 7 derived weather features), and elapsed-time AQ lag/rolling semantics (`src/features/air_quality.py`, 14 AQ features) without generating future `aq_value` targets.
- **Leakage & Run-Identity Safeguards:** Enforces `aq_observations.valid_timestamp_ist <= forecast_origin_ist` (excluding `confirmed_invalid`/`strongly_suspicious` QA categories), enforces `fetched_at_ist <= forecast_origin_ist` on weather runs, selects a single `forecast_run_id` (`assert_single_forecast_run()`), and preserves `issue_time_ist = NULL` semantics.
- **Station Availability & Missing-Data Preservation:** Uses `fresh` `site_5102` observations, excludes stale `site_5399` and disabled `site_5106` AQ inputs without fabricating history, preserves `NULL`s natively, and records `aq_freshness_status`, `aq_roll_mean_168h_available`, `aq_history_sufficient`, `missing_features_json`, and provenance per `(forecast_origin_ist, station_id, parameter_name, horizon_hours, forecast_run_id)`.
- **Tests & Smoke Test:** `tests/test_live_features.py` (`unittest`, 2 comprehensive test methods; `94/94` full suite passing). Live smoke test (`python -m src.features.live_features --forecast-origin-ist 2026-12-09T14:00:00+05:30`, `feature_run_id=8214631be7ff4b85ad1a8910ef3a8cbd`) generated `18` rows (`3` stations × `2` pollutants × `3` horizons) anchored to `icon_global_20261209T130340_ist`.

### 3.30 Production AQ Forecast Inference (Phase 10E / Phase 6)

Implemented routed station-level forecast inference in `src/models/live_inference.py`, reading from `data/live/live_features.duckdb` (`read_only=True`) and persisting versioned predictions into isolated `data/live/forecasts_serving.duckdb`:

- **Verified Artifact Loading:** Loads the 12 frozen `icon_global_backtest` `.joblib` bundles (`6` `res_ctrl` using 38 numeric features + `station_id`, `6` `abs_hgbr` using 39 numeric features + `station_id`), verifies SHA-256 checksums against `experiment_manifest.json` before `joblib.load()`, unwraps bundle estimators cleanly, and reconstructs residual predictions as `aq_roll_mean_168h + r_hat`.
- **Policy-Driven Routing (`config/routing_policy.json`):**
  - `24h` (`PM2.5`, `PM10`): primary `res_ctrl`, fallback chain `["abs_hgbr", "origin_persistence"]`.
  - `48h` & `72h` (`PM2.5`, `PM10`): primary `rolling_mean_168h` with `res_ctrl` shadow evaluation, fallback chain `["res_ctrl", "origin_persistence"]`.
  - Missing `aq_roll_mean_168h` routes to `abs_hgbr` (`reliability_tier="low"`); all 7 weather vars missing routes to `rolling_mean_168h` (`reliability_tier="low"`); disabled, offline, stale, or insufficient-history stations emit explicit `unavailable` records (`prediction_value=NULL`, `reliability_tier="unavailable"`).
- **Serving Schema (`data/live/forecasts_serving.duckdb`):** `schema_metadata`, `aq_predictions` (validated via `PredictionRecord`, carrying `inference_run_id`, `feature_run_id`, `source_weather_run_id`, `routing_decision`, `fallback_used`, `availability_status`, `reliability_tier`, `reliability_reasons_json`, `shadow_model_id`, `shadow_prediction_value`), and `inference_runs`.
- **Tests & Smoke Test:** `tests/test_live_inference.py` (`unittest`, 3 test methods; `97/97` full suite passing). Live smoke test (`inference_run_id=58a7b4603c2c4723bb6a710774ef3d5b`) evaluated `18` rows (`6` `available` for `site_5102` at `moderate` reliability, `12` `unavailable` for `site_5106` and `site_5399`).

### 3.31 CPCB National AQI Calculation & Proxy Separation (Phase 10F / Phase 8)

Implemented official CPCB National Air Quality Index (CUPS/82/2014-15) sub-index calculation, data-sufficiency checks, and observed-vs-forecast separation in `config/cpcb_aqi_breakpoints.json` and `src/aqi/cpcb_aqi.py`:

- **Authoritative Breakpoints (`config/cpcb_aqi_breakpoints.json`):** `PM2.5` (`0–30`, `31–60`, `61–90`, `91–120`, `121–250`, `>250` Severe) and `PM10` (`0–50`, `51–100`, `101–250`, `251–350`, `351–430`, `>430` Severe) in `ug/m3`, using half-up integer rounding and piecewise linear interpolation. Concentrations above `250`/`430` are flagged `exceeds_defined_upper_breakpoint=True` (`category="Severe"`, `sub_index=NULL`) without inventing unofficial upper breakpoints.
- **Official Sufficiency Rules:** Sub-indices require `>= 16` valid hourly observations in the 24h window (`[as_of - 23h, as_of]`). Official overall CPCB AQI requires `>= 3` eligible pollutants including at least one of `PM2.5` or `PM10`; because ERR models only `PM2.5` and `PM10`, `is_official_cpcb_aqi` is `False` (`official_aqi=NULL`, `official_status="insufficient_pollutants_for_official_cpcb_aqi"`), while reporting `pm_partial_sub_index` and `dominant_particulate_pollutant`.
- **Observed vs. Forecast Separation (`data/live/forecasts_serving.duckdb`):** Persists observed 24h AQI into `observed_aqi_snapshots` (`input_type="observed_24h_mean"`) separately from point-hour forecast proxies in `forecast_aqi_proxies` (`input_type="forecast_point_hour_proxy"`, `aqi_mode="instantaneous_subindex_proxy"`, `is_official_cpcb_aqi=False`).
- **Tests & Smoke Test:** `tests/test_cpcb_aqi.py` (`unittest`, 4 test methods; `101/101` full suite passing). Live check (`as_of=2026-12-09T11:00:00+05:30`) produced `site_5102` observed `22/24`h `pm_partial_sub_index=190` (`PM2.5` dominant) and forecast proxies `102`/`162`/`162` (`moderate`), with `site_5106` and `site_5399` `unavailable`.

---

## 5. Proposed Architecture: Caching & Data Flow (Draft)

> **Status:** Proposed / potential architecture only — **not yet implemented**.

The diagram below illustrates a potential caching architecture for future ERR data ingestion and serving workflows:

![Potential Caching Architecture](assets/potential_caching_architecture.png)

---

## 4. Current Development Status

Completed:
- Python environment configured.
- XKDR API connection established.
- Dataset metadata inspected.
- Mumbai station metadata retrieved.
- Historical PM2.5 and PM10 measurements retrieved.
- Initial hourly completeness analysis implemented.

In progress:
- Multi-station data-quality comparison.
- Historical data extraction.
- Data cleaning and preprocessing.

Not yet implemented:
- Live data ingestion.
- Weather data integration.
- Forecasting models.
- AQI calculation.
