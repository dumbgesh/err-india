# ERR — Development Roadmap

**An ML-driven air quality intelligence platform for India.**

This roadmap tracks ERR's development from initial research and data exploration to historical analysis, forecasting, and deployment.

### Development overview

🟢 Completed &nbsp; | &nbsp; ⚪ Upcoming

```mermaid
flowchart LR
    A["PROJECT FOUNDATION<br/>Setup · Python · Git · Environment"]
    B["DATA EXPLORATION<br/>XKDR API · Stations · Historical data"]
    C["DATA QUALITY RESEARCH<br/>Station comparison · Seasonal analysis"]
    D["SCALABLE DATA PIPELINE<br/>Parquet · DuckDB · 2024 validation"]
    E["HISTORICAL & QA<br/>2019–2026 continuity · Anomaly QA"]
    F["WEATHER FEASIBILITY<br/>ERA5 pilot · Backtest feasibility"]
    G["WEATHER & FEATURES<br/>Ingestion · Forecast prep · Alignment"]
    H["ML FORECASTING<br/>Baselines · ML · 24/48/72h eval"]
    I["API & DEPLOYMENT<br/>API · Frontend · Release"]

    A --> B --> C --> D --> E --> F --> G --> H --> I

    classDef done fill:#dcfce7,stroke:#16a34a,color:#14532d,stroke-width:2px;
    classDef todo fill:#eeeeee,stroke:#999999,color:#444444,stroke-width:1.5px;

    class A,B,C,D,E,F,G done;
    class H,I todo;

    linkStyle 0,1,2,3,4,5 stroke:#16a34a,stroke-width:2px;
    linkStyle 6,7 stroke:#999999,stroke-width:1.5px;
```

---

### Development progress

#### 01. Project foundation

<sub>🟢 COMPLETED</sub>

- Project conception and scope definition.
- Python environment and dependencies.
- Git repository and branch structure.
- Project documentation and README.

#### 02. Data exploration

<sub>🟢 COMPLETED</sub>

- XKDR API documentation and authentication.
- Historical dataset metadata inspection.
- Station and pollutant exploration.
- Mumbai monitoring station selection.
- Initial historical measurement inspection.

#### 03. Data quality research

<sub>🟢 COMPLETED</sub>

- Single-station hourly data-quality analysis.
- Three-station comparison.
- Seasonal stability comparison across four 2024 windows.
- Missing observations and reporting-gap investigation.

#### 04. Scalable data pipeline

<sub>🟢 COMPLETED</sub>

- XKDR bulk Parquet feasibility investigation.
- Authenticated HTTP Range request validation.
- DuckDB and `httpfs` integration.
- August 2024 validation against the XKDR measurements API.
- DuckDB implementation audit.
- Full 2024 annual pilot across 12 monthly partitions.

#### 05. Historical continuity & measurement QA

<sub>🟢 COMPLETED</sub>

- Full historical continuity analysis (June 2019 – November 2026, 90 partitions).
- Measurement quality screening across 234,645 observations.
- Targeted anomaly investigation (saturation ceiling & multi-day flatlines).
- Preliminary non-destructive QA policy.

#### 06. Weather source feasibility & validation pilots

<sub>🟢 COMPLETED</sub>

- Open-Meteo Historical Weather (`ERA5`) and Forecast API feasibility.
- February 2024 historical weather validation pilot and 100% AQ-weather join.
- Historical forecast backtesting feasibility using Open-Meteo Previous Model Runs (`icon_global`, 24h/48h/72h).

#### 07. Weather ingestion & feature alignment

<sub>🟢 COMPLETED</sub>

- ✅ Broader multi-season historical weather validation (`validate_weather_seasons.py`, 12/12 passed).
- ✅ Full historical weather ingestion (`ERA5`, 2019–2026, 16/16 chunks, 131,232 rows).
- ✅ Archived forecast weather ingestion (`icon_global`, 2024–2026, 70/70 chunks, 152,496 rows).
- ✅ Air-quality and weather feature alignment with QA target masking (`build_aligned_dataset.py`).

#### 08. Machine learning & evaluation

<sub>⚪ UPCOMING (IN PROGRESS)</sub>

- ✅ Phase 08 feature engineering pipeline (`temporal.py`, `air_quality.py`, `weather.py`, `build_features.py`, 6 datasets, 20/20 tests).
- ✅ Phase 09 chronological train/val/test split pipeline (`src/models/split_datasets.py`, 18 split Parquets + `split_manifest.json`, Protocol A ERA5 & Protocol B ICON Global, 23/23 tests).
- ✅ Persistence and seasonal baseline models (`src/models/baselines.py`, `src/models/evaluate_baselines.py`, 240 metric rows, 25/25 tests).
- ✅ First ML benchmark — `HistGradientBoostingRegressor` (`src/models/train_models.py`, `model_utils.py`, 12 models, validation-only evaluation, 30/30 tests).
- ✅ Residual-target HGBR benchmark (`src/models/train_residual_models.py`, 12 models, matched-subset beats abs HGBR `28/36` & best baseline `20/36`, 49/49 tests).
- ✅ ERA5 recency-weighted & rolling-window residual HGBR (`src/models/train_recency_residual_models.py`, 30 models, `hl_180d` `72h` `PM2.5` `+7.45%` RMSE, 52/52 tests).
- ✅ Residual HGBR feature ablation (`src/models/train_feature_ablation.py`, 72 models across 6 arms, 54/54 tests).
- ✅ Cross-experiment synthesis & candidate selection (`docs/model_selection_analysis.md`, pre-test audited on validation only; test split untouched).
- ✅ Chronological backtesting and evaluation at 24h, 48h, and 72h horizons (`src/models/evaluate_final_test.py`, 30 frozen models, `data/processed/final_evaluation/`, 55/55 tests).
- ✅ Post-test error diagnostics (`docs/post_test_error_diagnostics.md`).
- ✅ Production forecasting architecture & readiness plan (`docs/production_forecasting_architecture.md`, read-only design).
- ✅ Production architecture gap analysis & 10-phase roadmap (`docs/production_architecture_gap_analysis.md`, read-only).
- ✅ Production Phase 1 — configuration & typed source contracts (`config/`, `src/config.py`, `src/contracts.py`, `.env.example`, `tests/test_config_and_contracts.py`, 68/68 tests).
- ✅ Production Phase 2 — live AQ ingestion (`src/ingestion/live_aq_ingest.py`, `data/live/aq_observations.duckdb` schema, `tests/test_live_aq_ingestion.py`, 77/77 tests; live XKDR `/v1/measurements` smoke test returned `HTTP 500` and was logged cleanly).
- ✅ XKDR live API investigation & operational AQ source evaluation (`docs/xkdr_live_api_investigation.md`, `docs/operational_aq_source_evaluation.md` — OpenAQ v3 recommended over `data.gov.in`/WAQI/XKDR for live 1h `ug/m3`).
- ✅ OpenAQ v3 operational source verification (`docs/openaq_station_verification.md` — `CONDITIONAL`: `site_5102` & `site_5399` verified active at `0.000 km` with `86%–88%` 30d coverage; `site_5106` stale since May 2026; `licenses: null` requires explicit dual attribution).
- ✅ OpenAQ v3 live AQ ingestion adapter (`src/ingestion/openaq_live_ingest.py`, pinned sensor mappings in `config/stations.json`, per-sensor freshness in `aq_sensor_freshness`, `site_5106` disabled, `tests/test_openaq_live_ingestion.py`, 86/86 tests; end-to-end live smoke test + idempotency verified on `data/live/aq_observations.duckdb`).
- ✅ Production Phase 3 — live ICON Global weather ingestion (`src/ingestion/live_weather_ingest.py`, `data/live/weather_forecasts.duckdb`, 2 unique grid cells deduplicated, single-run isolation, `tests/test_live_weather_ingestion.py`, 92/92 tests; live smoke test `192` rows across `96h` horizon).
- ✅ Production Phase 5 — incremental live feature generation (`src/features/live_features.py`, `data/live/live_features.duckdb`, 39 declared inputs reused, anti-leakage & single-run guards, `tests/test_live_features.py`, 94/94 tests).
- ✅ Production Phase 6 — production AQ forecast inference & routing (`src/models/live_inference.py`, `data/live/forecasts_serving.duckdb`, 12 SHA-256-verified `icon_global_backtest` artifacts, `tests/test_live_inference.py`, 97/97 tests).
- ✅ Production Phase 8 — CPCB National AQI calculation & observed/forecast proxy separation (`config/cpcb_aqi_breakpoints.json`, `src/aqi/cpcb_aqi.py`, `observed_aqi_snapshots`, `forecast_aqi_proxies`, `tests/test_cpcb_aqi.py`, 101/101 tests).
- ⬜ Forecast confidence and reliability assessment.

#### 09. API, frontend & deployment

<sub>⚪ UPCOMING</sub>

- Live air-quality and weather forecast ingestion.
- API and frontend integration.
- End-to-end testing, monitoring, and public release.

---

### Current development focus

**Baseline forecasting & chronological evaluation**

Phase 07 is complete: historical `ERA5` weather, archived `icon_global` forecasts (`24h`/`48h`/`72h`), and QA-flagged AQ–weather aligned Parquet datasets are built and verified.

**Next major milestone:** Implement persistence/seasonal baselines and chronological ML forecasting models evaluated at `24h`, `48h`, and `72h` horizons.

---

*This roadmap reflects completed experiments and planned development. Upcoming stages are not yet implemented or validated.*
