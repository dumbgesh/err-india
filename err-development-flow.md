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
- ⬜ Chronological backtesting and evaluation at 24h, 48h, and 72h horizons.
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
