# ERR — Production Forecasting Architecture & Readiness Plan

Read-only architecture and operational readiness blueprint following completion of the Phase 09 research cycle (`docs/model_selection_analysis.md`, `data/processed/final_evaluation/`, and `docs/post_test_error_diagnostics.md`). **No code, datasets, models, or predictions were modified.**

---

## 1. Current Capabilities

- **AQ Discovery & Historical QA (`src/ingestion/`, `src/preprocessing/`):** XKDR API inspection (`inspect_xkdr.py`), historical DuckDB analysis, and non-destructive QA screening (`screen_measurement_quality.py`, `qa_policy.json`) classifying `confirmed_invalid`, `strongly_suspicious`, `requires_further_investigation`, and `plausible_environmental_event`.
- **Weather Ingestion (`src/ingestion/`):** Deduplicated 3-station → 2-grid-cell mapping (`station_grid_mapping.csv`), bounded retries, atomic Parquet writes, and 8-point SHA-256 verification for historical `ERA5` (`ingest_historical_era5.py`) and archived `icon_global` (`ingest_archive_forecasts.py`).
- **Leakage-Safe Feature & Split Pipelines (`src/features/`, `src/models/`):** Elapsed-time 168h AQ rolling/lag features (`air_quality.py`), derived weather (`weather.py`), IST temporal encodings (`temporal.py`), and chronological splits (`split_datasets.py`).
- **Trained Benchmark Artifacts (`data/processed/ml_experiments/`):** `abs_hgbr`, `res_ctrl`, `hl_180d`, `aq_only`, plus 4 non-ML baselines (`baseline_results/`) and locked test evaluation (`final_evaluation/`, `55/55` tests passing).

---

## 2. Missing Capabilities (Gaps for Production)

1. **Live AQ & Operational Weather Ingestion:** No incremental live XKDR (or CPCB/OpenAQ fallback) ingestion; no live operational `icon_global` forecast fetcher (`api.open-meteo.com/v1/forecast` for `0h`–`72h` horizons with `issue_time` tracking).
2. **Station Availability & Cutoff Tracking:** `site_5102` (`2025-09-01`) and `site_5106` (`2025-08-30`) stopped reporting in XKDR; no automated station health/heartbeat registry exists.
3. **Incremental QA & Feature Service:** `screen_measurement_quality.py` and `build_features.py` run as full-history batch jobs rather than sliding `168h+` operational windows.
4. **Inference Router, Fallback & Versioning:** No automated model-routing service, `NULL`-reference fallback, or prediction versioning/audit log.
5. **CPCB AQI Calculation Layer:** Not yet implemented.
6. **Serving API, Scheduler & Monitoring:** `config/` is empty; no FastAPI/HTTP service, cron/task scheduler, freshness indicators, or drift alerts exist.

---

## 3. Proposed Operational Architecture & Strict Data Separation

Keep six distinct storage zones (never substituting `ERA5` historical reanalysis for live operational forecast weather):

| Zone | Storage Path / Table | Update Cadence | Purpose |
| --- | --- | --- | --- |
| **1. Historical AQ** | `data/raw/aq_historical/` (Parquet) | Immutable / monthly backfill | Offline training & backtesting (`2019–2026`). |
| **2. Live AQ** | `data/live/aq_observations.duckdb` | Hourly (`:10` IST) | Rolling `30d` live observations + live QA flags. |
| **3. Historical Reanalysis (`ERA5`)** | `data/raw/weather_historical/era5/` | Batch backfill only | Offline `ERA5` training/research only — **never used for live operational forecasts**. |
| **4. Archived Forecasts (`icon_global`)** | `data/raw/weather_forecasts_archive/` | Monthly archive sync | Offline backtesting (`24h`/`48h`/`72h`). |
| **5. Operational Forecasts (`icon_global`)** | `data/live/weather_forecasts.duckdb` | Every `6h` (00/06/12/18Z) | Live `0h`–`72h` weather forecasts with explicit `issue_time_utc` and `lead_hours`. |
| **6. Predictions & AQI** | `data/live/forecasts_serving.duckdb` | Hourly (`:20` IST) | Versioned AQ + AQI forecasts, model metadata, and reliability flags. |

---

## 4. End-to-End Operational Data Flow

1. **Hourly Live AQ Ingestion (`:10` IST):** Fetch latest station readings, upsert idempotently on `(station_id, parameter_name, valid_timestamp_ist)`, and update station availability (`active`, `stale`, `offline`).
2. **Live QA Gate:** Apply `qa_policy.json` thresholds incrementally (`confirmed_invalid`, `strongly_suspicious`, `requires_further_investigation`, `plausible_environmental_event`). Never zero-fill missing readings.
3. **6-Hourly Operational Weather Forecast Ingestion:** Fetch `icon_global` (`timezone=Asia/Kolkata`, `forecast_days=4`) for deduplicated grid cells; validate timestamps, schema, and physical bounds.
4. **Incremental Feature Generation (`:15` IST):** Query trailing `168h+` eligible live AQ (`>= t_origin - 168h`) + latest operational `icon_global` forecast at `(valid_timestamp_ist, lead_hours)` using the frozen `38`/`39`-feature definitions.
5. **Inference & Fallback (`:20` IST):** Run frozen candidate router at `24h`, `48h`, `72h` for `PM2.5` and `PM10`.
6. **CPCB AQI Calculation:** Compute 24h rolling/forecasted `PM2.5` & `PM10` sub-indices, dominant pollutant, and AQI category.
7. **API Delivery (`FastAPI`):** Serve latest versioned forecasts, data freshness timestamps, and reliability metadata to the frontend.

---

## 5. Model Routing & Fallback Logic (Evidence-Grounded)

Based on `docs/model_selection_analysis.md`, `data/processed/final_evaluation/final_test_metrics.csv`, and `docs/post_test_error_diagnostics.md`:

- **Primary Operational Weather Source:** Live `icon_global` operational forecasts (for `24h`–`72h` horizons). Note that in `2026` (`site_5399` only), `rolling_mean_168h` outperformed `icon_global` ML models at `48h`/`72h` (`14.74`/`15.18` `PM2.5`, `36.56`/`36.96` `PM10`), whereas on `ERA5` `24h`–`72h` `res_ctrl` / `aq_only` / `abs_hgbr` beat baselines.
- **Recommended Routing Table (Until Multi-Year `icon_global` Retraining — see `docs/production_architecture_gap_analysis.md`):**
  - **`24h` `PM2.5`:** Primary `res_ctrl` (`icon_global` operational weather); if `aq_origin_lag_0h` is non-null and `res_ctrl` fails, fallback to `origin_persistence` (`12.90` test RMSE).
  - **`24h` `PM10`:** Primary `res_ctrl` (`33.19` test RMSE, `-0.52` bias); fallback `abs_hgbr` (`32.02` test RMSE, `-3.43` bias) -> `origin_persistence` (`34.23`).
  - **`48h` & `72h` (`PM2.5` & `PM10`):** Serve **`rolling_mean_168h`** as primary (with `res_ctrl` in shadow mode) until multi-year `2024–2026` `icon_global` retraining resolves `2026` Winter (`-31.30` bias) and September (`+10.09` bias) drift. (`hl_180d` and `aq_only` were evaluated on `ERA5` `PM2.5` only and are **not** `icon_global` production candidates.)
- **Explicit Failure & Missingness Fallbacks (Never Zero-Fill):**
  - **Missing `aq_roll_mean_168h` (`NULL`):** Route automatically to **`abs_hgbr`** (native `NaN` handling, `100%` coverage) and downgrade reliability to `low` (`fallback_reason = "missing_aq_roll_mean_168h"`).
  - **Missing Weather Variables:** Preserve `NaN` (native HGBR routing); if **all** 7 forecast weather variables are unavailable, fall back to **`rolling_mean_168h`** (never an unevaluated `icon_global` `aq_only` model) and downgrade reliability to `low`.
  - **Insufficient Station History (`< 24h` eligible AQ):** Do not issue ML forecast; return `status = "insufficient_history"` (`NULL` prediction).
  - **Model Artifact / Inference Error:** Catch exception, log alert, fall back to `rolling_mean_168h` (if available) or `origin_persistence`, and tag `fallback_reason = "inference_error"`.
  - **Extreme Events (`>= p90`) & Seasonal Shifts:** Do not clip or ad-hoc rescale; attach explicit `extreme_regime_warning` when recent `aq_roll_mean_24h` exceeds training `p90` (`~65–80` `PM2.5`, `~147–175` `PM10`), noting historical peak underprediction (`bias` `-10.8` to `-71.8`).

---

## 6. Forecast Reliability Framework (Without Uncalibrated Probabilities)

Never emit fabricated "% confidence" scores. Expose five structured, auditable dimensions per forecast:

1. **Data Availability:** `aq_roll_count_168h / 168`, `aq_origin_lag_0h_present` (`bool`), `weather_forecast_complete` (`bool`), `station_status` (`active | stale | offline`).
2. **Data Quality:** Share of trailing `24h`/`168h` AQ observations with `is_primary_training_eligible = TRUE` vs `requires_further_investigation` / `strongly_suspicious`.
3. **Model Applicability:** `in_distribution_station` (`bool`), `in_distribution_season` (`bool` — flags `site_5399` Post-Monsoon `icon` gap), `fallback_used` (`none | abs_hgbr | rolling_mean_168h | origin_persistence`).
4. **Historical Validation Performance:** Attach static lookup of locked test `RMSE`, `MAE`, and `mean_bias` for the exact `(model, protocol, horizon, pollutant)`.
5. **Qualitative Reliability Tier (`high | moderate | low | unavailable`):** Deterministic rule combining (1)–(3) (e.g., `low` whenever `aq_roll_mean_168h` is `NULL`, `weather_forecast_complete = FALSE`, or `station_status != active`), plus uncalibrated `±RMSE` reference band clearly labeled as historical test error rather than a calibrated prediction interval.

---

## 7. CPCB National AQI Calculation Requirements (Design Only)

Following the Central Pollution Control Board (CPCB) National Air Quality Index (IND-AQI) methodology:

- **Sub-Index Calculation:** Linear piecewise interpolation across CPCB concentration breakpoints (`Good` 0–50, `Satisfactory` 51–100, `Moderate` 101–200, `Poor` 201–300, `Very Poor` 301–400, `Severe` 401–500) for `PM2.5` (`0–30, 31–60, 61–90, 91–120, 121–250, 250+` µg/m³) and `PM10` (`0–50, 51–100, 101–250, 251–350, 351–430, 430+` µg/m³) — *to be cross-checked against the official CPCB NAQI technical document before coding*.
- **Averaging Period & Data Sufficiency:** CPCB IND-AQI requires **24-hour average** concentrations (`>= 16` valid hourly readings in the 24h window for observed AQI). For **forecasted AQI** at `24h`, `48h`, `72h`: either forecast hourly `PM2.5`/`PM10` over `[t_target - 23h, t_target]` and compute the 24h mean (requires predicting all intermediate hours `1..H`), **or** clearly label point-hour AQI estimates as `"instantaneous_subindex_proxy"` (not official 24h CPCB AQI).
- **Dominant Pollutant & Unavailable Pollutants:** `AQI = max(I_PM2.5, I_PM10)` with `dominant_pollutant = argmax`. Official CPCB AQI requires at least `3` pollutants (one being `PM2.5` or `PM10`); since ERR currently models `PM2.5` and `PM10` only, expose `aqi_scope = "particulate_2_pollutant_partial"` rather than claiming full 8-pollutant CPCB compliance. If one of `PM2.5`/`PM10` is unavailable, compute sub-index for the available pollutant and flag `partial_single_pollutant`.

---

## 8. Storage, Scheduling, API & Monitoring Design

Appropriate for single-node Windows/Linux deployment (4 CPU cores, local DuckDB + FastAPI, no Kubernetes/Spark overhead):

- **Storage:** Local DuckDB files (`aq_observations.duckdb`, `weather_forecasts.duckdb`, `forecasts_serving.duckdb`) with immutable Parquet daily snapshots for auditability.
- **Scheduling:** OS Task Scheduler / `systemd` / lightweight Python runner: AQ ingest (`:10` hourly), Weather ingest (`01:00, 07:00, 13:00, 19:00` IST), Feature + Inference + AQI (`:20` hourly).
- **API Structure (`FastAPI`):**
  - `GET /health` (service + ingestion freshness timestamps)
  - `GET /stations` (station metadata, `active/stale/offline` status, last `collected_at`)
  - `GET /forecasts?station_id=...&horizon=24|48|72` (versioned AQ + AQI forecasts, fallback flags, reliability tier, historical `RMSE`/`MAE`)
- **Versioning, Freshness & Failure Recovery:** Every inference run writes an immutable `forecast_run_id` (`YYYYMMDDTHHMM_gitsha_modelsha`), `data_freshness_minutes`, and `forecast_issue_time_ist`. On transient API failures, retain last valid operational forecast (`max_staleness = 12h` for weather) with stale indicator rather than crashing.

---

## 9. Operational Risks

1. **Station Dropouts (`site_5102`, `site_5106`):** Only 1 of 3 Mumbai stations (`site_5399`) reported after `2025-09-01` in XKDR; live deployment requires an active AQ data feed (CPCB/OpenAQ/XKDR live).
2. **ICON Single-Year Training Drift:** Current `icon_global` models were trained on `2024` only and underperformed `rolling_mean_168h` at `48h`/`72h` in `2026`.
3. **24h-Average vs. Hourly AQI Gap:** Official CPCB AQI requires 24h averages, whereas current models predict single target hours (`24h`, `48h`, `72h`).

---

## 10. Phased Implementation Roadmap

1. **Phase 10A — Live Ingestion & QA (`config/`, `src/ingestion/live_*.py`):** Station registry, live AQ + operational `icon_global` fetchers, incremental QA gate.
2. **Phase 10B — Multi-Year `icon_global` Retraining & Hourly Trajectory:** Retrain `icon_global` models on `2024–2025` (validating on `2026`) and evaluate `1h..72h` hourly sequence or 24h-rolling targets for true CPCB AQI.
3. **Phase 10C — Inference Router, Fallback & CPCB AQI (`src/serving/`):** Implement model router, `NULL`-reference fallback, reliability tiers, and verified CPCB AQI module.
4. **Phase 10D — FastAPI Service, Scheduler & Monitoring:** Build `/health`, `/stations`, `/forecasts` endpoints, freshness/drift logging, and integration tests.
