# ERR — XKDR Live API Failure Investigation

**Date (IST):** `2026-12-08`  
**Investigated Run ID:** `5d5c2ec16ab54112929fd7aa6ce984b9` (`data/live/aq_observations.duckdb`)

---

## 1. Failed Request Configuration (Secrets Excluded)

Recorded in `aq_ingestion_runs` (`data/live/aq_observations.duckdb`) during the Phase 2 smoke test (`python -m src.ingestion.live_aq_ingest --lookback-hours 72`):

- **Endpoint:** `GET https://airquality.xkdr.org/v1/measurements`
- **Authentication:** `Authorization: Bearer <REDACTED>` (loaded from `XKDR_API_KEY` via `load_app_config()`)
- **Query Parameters (`request_params_json`):**
  - `station`: `["site_5102", "site_5106", "site_5399"]`
  - `parameter`: `["PM2.5", "PM10"]`
  - `start`: `"2026-12-05"`
  - `end`: `"2026-12-08"`
  - `agg`: `"hourly"`
  - `format`: `"json"`
  - `limit`: `null` (omitted)
- **Timestamps:**
  - `requested_at_ist`: `2026-12-08T16:53:16.400809+05:30`
  - `ingested_at_ist`: `2026-12-08T16:53:31.120000+05:30`
- **Outcome:** `response_status = "failed"`, `error_message = 'XKDR API HTTP 500: {"error":"internal_error","detail":"Internal Server Error"}'`

---

## 2. Comparison with Documented API Contract & Historical Scripts

| Aspect | Documented Contract (`docs/xkdr_api_documentation.md`) & `src/ingestion/inspect_measurements.py` | Phase 2 Request (`src/ingestion/live_aq_ingest.py`) | Match? |
|---|---|---|---|
| Base URL & Path | `https://airquality.xkdr.org/v1/measurements` | `https://airquality.xkdr.org/v1/measurements` | Yes |
| Auth Header | `Authorization: Bearer <token>` | `Authorization: Bearer <token>` | Yes |
| Repeatable `station` / `parameter` | Repeated `("station", ...)`, `("parameter", ...)` | Repeated `("station", ...)`, `("parameter", ...)` | Yes |
| Date Format | `YYYY-MM-DD` (IST) | `2026-12-05` to `2026-12-08` (IST) | Yes |
| Aggregation & Format | `agg=hourly`, `format=json` | `agg=hourly`, `format=json` | Yes |

All request headers, authentication, endpoint URL, and query parameter names/formats matched the documented XKDR API contract and `src/ingestion/inspect_measurements.py`.

---

## 3. Diagnostic Requests & Actual Responses

Four read-only diagnostic requests were executed against the live XKDR API without modifying `data/live/aq_observations.duckdb` or historical datasets:

| # | Request | HTTP Status | Key Response Details |
|---|---|---|---|
| 1 | `GET /v1/meta` | `200 OK` | `your_tier: "full"`, `max_rows_per_query: null`, `exported_at: "2026-11-24T06:54:03+00:00"`, `first_month: "2009-01"`, `last_month: "2026-11"`, `year` & `month` listed as `"hive partition"`. |
| 2 | `GET /v1/stations?city=Mumbai` | `200 OK` | `site_5399` `last_seen: "2026-11-08T23:00:00"`; `site_5102` `last_seen: "2025-09-01T00:00:00"`; `site_5106` `last_seen: "2025-08-30T02:00:00"`. |
| 3 | `GET /v1/measurements?station=site_5399&parameter=PM2.5&start=2026-11-20&end=2026-11-21&agg=hourly&format=json` | `200 OK` | `X-Row-Count: 0`, `X-Truncated: false`, `data: []` (valid empty response within published `last_month: 2026-11`). |
| 4 | `GET /v1/measurements?station=site_5399&parameter=PM2.5&start=2026-12-05&end=2026-12-06&agg=hourly&format=json` | `500 Internal Server Error` | `{"error":"internal_error","detail":"Internal Server Error"}` (single station, single pollutant, 2-day window in `2026-12`). |

---

## 4. Root Cause Classification

- **Authentication / Account:** **Ruled out** — `GET /v1/meta`, `GET /v1/stations`, and `GET /v1/measurements` (`2026-11`) all succeeded with `HTTP 200` under `your_tier: "full"`.
- **Endpoint-wide outage:** **Ruled out** — `/v1/measurements` returned `200 OK` for `2026-11-20..2026-11-21`.
- **Station-specific / Parameter-specific / Multi-filter syntax:** **Ruled out** — Request #4 used a single active station (`site_5399`), a single pollutant (`PM2.5`), and identical `agg=hourly&format=json` syntax, yet still triggered `HTTP 500`.
- **Time-window-specific (`2026-12` beyond `last_month: 2026-11`):** **Established root cause.**
  - XKDR's dataset is hive-partitioned by `year`/`month` and was last exported on `2026-11-24T06:54:03+00:00` with `last_month: "2026-11"`.
  - Querying `start=2026-12-05` (`month=12`, where no published hive partition exists yet) triggers an unhandled server-side `HTTP 500` (`internal_error`) on `/v1/measurements` instead of an empty `200` or `400`/`404`.
  - Furthermore, XKDR `/v1/stations` confirms that even the most recent Mumbai station (`site_5399`) only has readings through `2026-11-08T23:00:00`, confirming XKDR is currently a **periodically exported historical/batch dataset**, not a real-time hourly live feed for `2026-12`.

---

## 5. Recommended Corrective Action

1. **Preserve Phase 2 `live_aq_ingest.py` behaviour as-is:** Do not mask `HTTP 500` errors or fabricate observations; the failed run record in `data/live/aq_observations.duckdb` is accurate operational telemetry.
2. **Operational AQ Feed Decision (for Live Production):**
   - Because XKDR is batch-exported (`exported_at: 2026-11-24`, `last_month: 2026-11`, Mumbai `last_seen: 2026-11-08`), **XKDR alone cannot supply real-time hourly AQ observations** for live `2026-12+` forecasting unless XKDR updates to continuous ingestion.
   - Before deploying live hourly inference, either integrate a real-time AQ source (e.g., direct CPCB CAAQM / OpenAQ v3 live feed) or pre-check `GET /v1/meta` (`last_month` / `exported_at`) in a future enhancement when using XKDR for near-real-time backfill so queries do not request unpublished future months.
3. **Optional Upstream Report:** Report the `HTTP 500` on `/v1/measurements` for post-`last_month` dates (`2026-12`) to the XKDR API maintainers so out-of-range months return an empty result or `400` rather than `500`.
