# ERR India

**Understanding air quality. Building towards better forecasts.**

ERR is an air quality intelligence and forecasting project focused on India. It combines historical pollution data, live station observations and weather forecasts to study air quality and predict PM2.5 and PM10 levels.

## What we're building

- Historical air quality analysis and station-level evaluation.
- Live pollution and weather data ingestion.
- 24, 48 and 72-hour air quality forecasting.
- CPCB-based PM2.5 and PM10 AQI calculations.

## Current progress

ERR currently operates with three pilot monitoring stations in Mumbai. Live data availability is still limited, and the project is working towards more reliable coverage.

Official overall CPCB AQI calculations, the forecasting API and the dashboard are still in development. Forecast AQI values are currently experimental.

## Getting started

```bash
git clone https://github.com/dumbgesh/err-india.git
cd err-india

python -m venv .venv
pip install -r requirements.txt
```

Configure your API credentials in a local `.env` file using `.env.example`.

Run the tests:

```bash
python -m unittest discover -s tests
```

## Project structure

| Directory | Purpose |
|---|---|
| `src/` | Core application |
| `config/` | Project configuration |
| `data/` | Datasets and local storage |
| `tests/` | Automated tests |
| `docs/` | Technical documentation |

For implementation details and research findings, see [`docs/`](docs/).

---

*ERR is a work in progress. The focus is on building reliable foundations before expanding coverage and capabilities.*
