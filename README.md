# ERR India

**An air quality intelligence and forecasting platform for India.**

ERR is moving from historical air-quality research into an operational forecasting pipeline for PM2.5 and PM10, combining station observations, numerical weather forecasts, and CPCB-aligned index calculations.

## Current capabilities

- **Historical research & evaluation:** Quality screening of CPCB/XKDR records, ERA5 and archived ICON weather alignment, and chronological backtesting across 24h, 48h, and 72h horizons.
- **Live data ingestion:** Hourly PM2.5 and PM10 ingestion via OpenAQ v3 with per-sensor freshness checks, and operational `icon_global` weather ingestion via Open-Meteo.
- **Live features & inference:** Incremental feature generation and routed station-level forecast inference stored in local DuckDB databases.
- **CPCB particulate AQI:** Piecewise-linear PM2.5 and PM10 sub-index calculation, keeping 24-hour observed indicators separate from experimental point-hour forecast AQI proxies.

## Current status and limitations

- Pilot coverage is limited to three Mumbai stations (`site_5102`, `site_5106`, `site_5399`); in the latest smoke test, only `site_5102` demonstrated fresh live AQ data, while `site_5399` was stale and `site_5106` is disabled.
- Official overall CPCB AQI is not yet available because ERR currently supports only PM2.5 and PM10 (CPCB rules require at least three eligible pollutants), and forecast AQI values are experimental proxies rather than official CPCB forecasts.
- The serving API, scheduled automation, and frontend dashboard are still pending.

## Repository

- `config/` — Station mappings, routing policy, runtime settings, and CPCB breakpoints.
- `src/` — Ingestion, preprocessing, feature engineering, modelling, AQI, and contracts.
- `tests/` — Automated unit and integration tests.
- `docs/` — Architecture, technical documentation, and verified observations.
- `data/` — Local raw, processed, and live datasets (ignored by Git).
- `err-development-flow.md` — Development phases and current status.

## Getting started

1. Clone the repository.
2. Create and activate a Python virtual environment.
3. Install dependencies:

   ```bash
   pip install -r requirements.txt
   ```

4. Copy `.env.example` to `.env` and set your credentials (`OPENAQ_API_KEY`, and `XKDR_API_KEY` if running historical XKDR scripts).
5. Run the test suite:

   ```bash
   python -m unittest discover -s tests
   ```

## Documentation

See `docs/documentation.md` for technical implementation details, `docs/observations.md` for verified findings, and `err-development-flow.md` for roadmap status.
