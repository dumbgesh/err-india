# ERR — Production Architecture Gap Analysis & Technical Decisions

Read-only gap resolution reviewing `docs/production_forecasting_architecture.md` against `docs/model_selection_analysis.md`, `data/processed/final_evaluation/final_test_metrics.csv`, `docs/post_test_error_diagnostics.md`, and `src/ingestion/ingest_archive_forecasts.py`. **No source code, datasets, models, or predictions were modified.**

---

## 1. Evidence-Based Model Routing Audit

**Important Distinction (Evaluated vs. Unevaluated Models):**
Only four ML candidate families were frozen and test-evaluated (`data/processed/final_evaluation/final_evaluation_manifest.json`):
- `abs_hgbr` (`12` models: `ERA5` & `ICON`, `24h`/`48h`/`72h`, `PM2.5`/`PM10`)
- `res_ctrl` (`12` models: `ERA5` & `ICON`, `24h`/`48h`/`72h`, `PM2.5`/`PM10`)
- `hl_180d` (`3` models: `ERA5` `PM2.5` `24h`/`48h`/`72h` **only** — **not** evaluated on `ICON` or `PM10`)
- `aq_only` (`3` models: `ERA5` `PM2.5` `24h`/`48h`/`72h` **only** — **not** test-evaluated on `ICON` or `PM10`)
All `4` non-ML baselines (`origin_persistence`, `rolling_mean_168h`, `rolling_mean_24h`, `seasonal_diurnal_climatology`) were evaluated on both protocols.

### Routing Matrix (`protocol × horizon × pollutant × availability`, `matched_168h` Evidence)

| Protocol | Horizon | Poll. | Availability Condition | Primary Model | Fallback Model | Val Evidence (RMSE) | Test Evidence (RMSE, Bias) | Coverage | Limitations & Downgrade Triggers |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `icon` (Live Ops) | `24h` | `PM2.5` | `roll_168h` & weather present | **`res_ctrl`** | `origin_persistence` | `12.495` (vs `abs` `12.269`, `pers` `11.885`*) | `13.777`, `+0.79` (`abs` `13.020`, `pers` `12.901`*) | `98.84%` val / `100%` test (`site_5399`) | Test is `site_5399` only; `origin_persistence` (`94.23%` cov) edges ML on `24h` `PM2.5`. Downgrade to `moderate` if `lag_0h` is `NULL`. |
| `icon` (Live Ops) | `24h` | `PM10` | `roll_168h` & weather present | **`res_ctrl`** | `abs_hgbr` -> `origin_persistence` | `31.448` (`abs` `29.909` skewed by `5399`) | `33.185`, `-0.52` (`abs` `32.019`, `-3.43`) | `98.82%` val / `100%` test | `abs_hgbr` has lower `5399` RMSE but collapsed on `5106` in `2025` (`+12.95` bias); keep `res_ctrl` primary. |
| `icon` (Live Ops) | `48h`/`72h` | `PM2.5` | `roll_168h` present | **`rolling_mean_168h`** (shadow `res_ctrl`) | `res_ctrl` / `origin_persistence` | `res_ctrl` `13.73`/`14.15` vs `r168` `14.34`/`15.01` | **`r168` `14.74`/`15.18`** vs `res_ctrl` `15.37`/`15.76` | `96.8%`–`97.9%` val / `100%` test | `2024`-only `ICON` training degrades in `2026` Winter & Sep (`+10.09` bias). Serve `r168` until multi-year `ICON` retrain. |
| `icon` (Live Ops) | `48h`/`72h` | `PM10` | `roll_168h` present | **`rolling_mean_168h`** (shadow `res_ctrl`) | `res_ctrl` / `origin_persistence` | `res_ctrl` `35.23`/`35.26` vs `r168` `35.74`/`36.83` | **`r168` `36.56`/`36.96`** vs `res_ctrl` `37.35`/`41.50` | `96.8%`–`97.8%` val / `100%` test | `res_ctrl` (`-31.30` Winter bias) & `abs_hgbr` (`-48.20`) underfit `2026` Winter `PM10` (`128.94`). |
| `icon` (Live Ops) | Any | Any | `roll_168h IS NULL` | **`abs_hgbr`** | `origin_persistence` | `abs_hgbr` `100%` cov | `abs_hgbr` `100%` cov (`~2x` gap error on ERA5) | `100%` | Force reliability = `low` (`missing_aq_roll_mean_168h`). |
| `era5` (Research Only) | `24h`/`48h` | `PM2.5` | `roll_168h` present | **`res_ctrl`** | `aq_only` -> `abs_hgbr` | `res_ctrl` `14.90` / `aq_only` `16.40` | `res_ctrl` `12.18` / `13.98` | `98.7%`–`99.3%` test | `ERA5` is historical reanalysis — **never** used in live ops. |
| `era5` (Research Only) | `72h` | `PM2.5` | `roll_168h` present | **`aq_only`** (alt `hl_180d`) | `rolling_mean_168h` | `hl_180d` `16.92` / `aq_only` `17.30` | **`aq_only` `15.02`** (`hl_180d` `15.18`, `r168` `15.08`) | `98.02%` test | `hl_180d` did not retain its `2024` advantage in `2025–2026` test; `aq_only` is simpler & slightly better. |
| `era5` (Research Only) | `24h`–`72h` | `PM10` | `roll_168h` present | **`res_ctrl`** (or `abs_hgbr`) | `rolling_mean_168h` | `res_ctrl` `35.25`/`39.06`/`41.08` | `abs` `29.33`/`32.68`/`33.99` vs `res` `30.72`/`33.65`/`35.18` | `98.0%`–`99.3%` test | `res_ctrl` maintains lowest bias (`+0.44` to `+1.40` vs `+2.23` to `+2.83`). |

---

## 2. Live `icon_global` Weather Compatibility Audit

Verified against `src/ingestion/ingest_archive_forecasts.py`:
- **Archived Semantics:** Open-Meteo Previous Model Runs API (`open-meteo-previous-runs`) exposes only `valid_timestamp_ist` (naive `Asia/Kolkata`, UTC+19800), `lead_hours_nominal` (`24`, `48`, `72`), and `lead_offset_tag` (`_previous_day1/2/3`). **Exact `issue_time` does not exist** and is not stored.
- **Live Operational API (`api.open-meteo.com/v1/forecast?models=icon_global`):** Returns hourly forecast arrays from the latest operational `icon_global` run (~`180h` horizon) without discrete `_previous_day1/2/3` tags.
- **Compatibility & Leakage Rules:**
  1. Never mix `ERA5` reanalysis into live inference.
  2. Anchor each live fetch with `fetched_at_ist` (and `forecast_run_id = YYYYMMDDTHHZ`). Select targets at `valid_timestamp_ist = t_origin + 24h/48h/72h` using only runs where `fetched_at_ist <= t_origin` (when simulating/backfilling).
  3. Compute the `7` derived weather features (`weather.py`) strictly **within a single `forecast_run_id`** across contiguous `valid_timestamp_ist` hours so 3h tendencies and 6h precipitation sums never span two different model initializations.
  4. **Required Live Metadata Contract:** `valid_timestamp_ist`, `lead_hours_nominal` (`24|48|72`), `forecast_run_id`, `fetched_at_ist`, `grid_id`, `grid_lat`, `grid_lon`, `model="icon_global"`, `source="open-meteo-forecast-live"`.

---

## 3. Missing-Data Fallback Policy (No Zero-Filling)

| Condition | Operational Behavior | Technical Availability | Reliability Tier |
| --- | --- | --- | --- |
| **Missing `aq_roll_mean_168h`** | Route to `abs_hgbr` (native `NaN` handling); never zero-fill `aq_roll_mean_168h`. | Available (`abs_hgbr`) | **`low`** (`~2x` gap RMSE observed in ERA5 test) |
| **Missing AQ Lags (`0h`, `1h`, `24h`, `48h`, `168h`)** | Preserve `NaN`; `res_ctrl` / `abs_hgbr` handle `NaN` natively. | Available | `moderate` if `lag_0h` is `NULL`, else `high` |
| **Missing Weather Variables** | Preserve `NaN` (native HGBR routing). If **all** 7 weather vars are missing, fall back to `rolling_mean_168h` (for `ICON` ops, since `aq_only` is unevaluated on `ICON`). | Available (`rolling_mean_168h`) | **`low`** (`weather_unavailable`) |
| **Insufficient Station History (`< 24h` eligible AQ)** | Do not issue ML forecast; return `NULL` (`status="insufficient_history"`). | Unavailable | **`unavailable`** |
| **Unavailable / Offline Station (`> 24h` no valid AQ)** | Mark station `offline`; halt new forecasts (`NULL`). | Unavailable | **`unavailable`** |
| **Stale AQ (`3h–24h` lag)** | Issue forecast with `aq_origin_lag_0h = NULL` if `aq_roll_mean_168h` exists. | Available | **`low`** (`stale_aq_observations`) |
| **Missing Forecast Lead (`24h`/`48h`/`72h`)** | Retain previous valid `icon_global` run up to `12h` max staleness; if `> 12h` stale, fall back to `rolling_mean_168h`. | Available (degraded) | **`low`** (`stale_weather_forecast`) |

---

## 4. Authoritative CPCB National AQI (IND-AQI) Requirements

- **Reference:** CPCB *National Air Quality Index* (NAQI / IND-AQI) specification (6 categories: `Good` `0–50`, `Satisfactory` `51–100`, `Moderate` `101–200`, `Poor` `201–300`, `Very Poor` `301–400`, `Severe` `401–500`).
- **Averaging & Sufficiency:** Requires **24-hour average** concentrations (`>= 16` valid hourly readings in the 24h window for observed AQI). Because current ERR models predict **single target hours** (`24h`, `48h`, `72h`), point-hour sub-indices must be labeled `aqi_mode = "instantaneous_subindex_proxy"` rather than official 24h CPCB AQI until full `1h..72h` hourly trajectories are modeled.
- **Multi-Pollutant Aggregation & Dominant Pollutant:** Official CPCB AQI requires at least `3` pollutants (with at least one of `PM2.5` or `PM10`), taking `AQI = max(I_p)` and `dominant_pollutant = argmax_p(I_p)`. Because ERR models `PM2.5` and `PM10` only, label outputs `aqi_scope = "particulate_2_pollutant_partial"` (or `single_pollutant_partial` if one pollutant is unavailable). Breakpoint tables must be stored in `config/cpcb_aqi_breakpoints.json` and verified against the official CPCB NAQI document prior to implementation.

---

## 5. Dependency-Ordered 10-Phase Implementation Roadmap

1. **Config & Contracts (`config/stations.json`, `config/routing_policy.json`, `config/cpcb_aqi_breakpoints.json`):** Zero-dependency JSON schemas; risk: drift between config and model manifests (mitigate with SHA-256 startup check).
2. **Live AQ Ingestion (`src/ingestion/live_aq_ingest.py`):** Depends on Phase 1; idempotent DuckDB upsert into `data/live/aq_observations.duckdb`; risk: XKDR station outages (`site_5102`/`5106`).
3. **Live Operational Weather Ingestion (`src/ingestion/live_weather_ingest.py`):** Depends on Phase 1; fetches `icon_global` (`0h–72h`) into `data/live/weather_forecasts.duckdb`; risk: API rate limits/outages (mitigate with `12h` stale-run retention).
4. **Live QA & Freshness Monitor (`src/preprocessing/live_qa_gate.py`):** Depends on Phases 1–3; incremental `qa_policy.json` checks + station heartbeat (`active/stale/offline`).
5. **Incremental Feature Generator (`src/features/live_features.py`):** Depends on Phases 2–4; reuses `temporal.py`, `air_quality.py`, `weather.py` over trailing `168h+` AQ + single `forecast_run_id` weather; test: parity against batch `build_features.py`.
6. **Inference & Routing Engine (`src/serving/router.py`):** Depends on Phases 1, 5; loads SHA-256-verified `.joblib` models + `rolling_mean_168h` / `origin_persistence` fallbacks; test: missing-ref & missing-weather fallback unit tests.
7. **Prediction Storage & Versioning (`src/serving/store.py`):** Depends on Phase 6; writes immutable `forecast_run_id` rows to `data/live/forecasts_serving.duckdb`.
8. **CPCB AQI Calculator (`src/serving/cpcb_aqi.py`):** Depends on Phases 1, 6; piecewise linear breakpoint interpolation + `particulate_2_pollutant_partial` / `instantaneous_subindex_proxy` tags.
9. **API Serving (`src/api/app.py`, FastAPI):** Depends on Phases 4, 7, 8; `/health`, `/stations`, `/forecasts` endpoints.
10. **Scheduling, Monitoring & Recovery (`scripts/run_hourly_cycle.py`):** Depends on Phases 2–9; single-node OS Task Scheduler / `systemd` + structured JSON logs.
