# ERR — Operational AQ Data Source Evaluation

**Date (IST):** `2026-12-08`  
**Context:** Following `docs/xkdr_live_api_investigation.md`, which established that XKDR (`/v1/meta`) is a batch-exported dataset (`exported_at: 2026-11-24T06:54:03+00:00`, `last_month: 2026-11`, Mumbai `last_seen: 2026-11-08`) rather than a real-time hourly feed, this report evaluates alternative sources for genuinely current `PM2.5` and `PM10` observations in `ug/m3`.

---

## 1. Source Comparison

| Criterion | **OpenAQ API v3** (`api.openaq.org/v3`) | **CPCB via OGD `data.gov.in`** (`3b01bcb8-...`) | **CPCB CCR Portal** (`app.cpcbccr.com`) | **WAQI / AQICN** (`api.waqi.info`) | **Open-Meteo AQ** (`air-quality-api...`) | **XKDR** (`airquality.xkdr.org/v1`) |
|---|---|---|---|---|---|---|
| **Data Type** | Station-level **observed** | Station-level **derived 24h AQI sub-index** | Station-level **observed** | Station-level **aggregated AQI / iaqi** | **Modelled** gridded (`CAMS ~40 km`) | Station-level **observed** (batch export) |
| **PM2.5 & PM10 in `ug/m3`?** | **Yes** (native `ug/m3`) | **No** (`pollutant_avg` is 0–500 AQI sub-index, 24h rolling) | Yes (via internal XHR) | Ambiguous (US-EPA AQI index vs raw `ug/m3` varies) | Yes (modelled, not observed) | Yes (`ug/m3`) |
| **Hourly Granularity?** | **Yes** (`/measurements/hourly`) | No (24h rolling AQI bulletin) | Yes | Hourly snapshots (no raw historical hourly API on free tier) | Hourly | Yes (`agg=hourly`) |
| **Authentication** | Free `X-API-Key` header | Free `api-key` query param | Undocumented XHR / anti-bot | Free `token` query param | No key (non-commercial) | Bearer `XKDR_API_KEY` |
| **License** | **CC BY 4.0** (attribution) | **GODL – India** (open, commercial OK w/ attribution) | No public API license | **Non-commercial only**; no caching/redistribution | CC BY 4.0 (non-commercial free) | Research/API tier |
| **Actual Latency** | **~1–4 hours** (upstream CPCB dependent) | Hourly bulletin updates (24h rolling window) | Near real-time | Near real-time | Model forecast | **Weeks/monthly** (`last_month: 2026-11`) |
| **Mumbai Coverage** | High (CPCB/MPCB/IITM network) | High (CPCB/MPCB/IITM network) | High | High | Gridded only | 3 stations (only `site_5399` active in 2026) |
| **Production Suitability** | **Primary candidate** | **Unsuitable** (24h sub-index, not 1h `ug/m3`; `15s` timeout observed) | **Unsuitable** (fragile/undocumented) | **Unsuitable** (ToS prohibits caching/commercial use) | **Unsuitable** (modelled, not ground truth) | **Backfill only** |

---

## 2. API and Licensing Details

### 2.1 OpenAQ API v3 (`https://api.openaq.org/v3`)
- **Authentication & Rate Limits:** Requires a free `X-API-Key` header for all endpoints (verified via live unauthenticated probe returning `HTTP 401`). Standard free keys are rate-limited to **60 requests/minute** (`x-ratelimit-limit`, `x-ratelimit-remaining`, `x-ratelimit-reset`), returning `HTTP 429` if exceeded.
- **Key Endpoints:**
  - `GET /v3/locations?iso=IN&...` (discover stations and `sensors_id`s)
  - `GET /v3/locations/{locations_id}/latest` (latest sensor readings)
  - `GET /v3/sensors/{sensors_id}/measurements/hourly?datetimeFrom=...&datetimeTo=...&limit=1000` (hourly `ug/m3` series)
- **Licensing:** Open data under **CC BY 4.0** (attribution required; commercial and derivative use permitted).
- **Historical Depth:** Multi-year historical hourly data stored per sensor.

### 2.2 CPCB CAAQM via `data.gov.in` (Resource `3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69`)
- **Authentication & Reliability:** Requires free `data.gov.in` API key (`api-key` parameter). Live probe (`2026-12-08`) timed out after `15s` (`ReadTimeoutError` on `api.data.gov.in:443`).
- **Critical Data Limitation:** Despite field names (`pollutant_min`, `pollutant_max`, `pollutant_avg`), CPCB's `3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69` resource publishes **dimensionless CPCB AQI sub-indices (0–500 scale)** computed from **24-hour rolling averages** for `PM2.5` and `PM10`, **not** raw 1-hour `ug/m3` concentrations. It cannot supply `aq_origin_lag_0h` (`1h` `ug/m3`) required by ERR's models.
- **Licensing:** **Government Open Data License – India (GODL)** (royalty-free commercial/derivative use with CPCB / `data.gov.in` attribution).

### 2.3 CPCB CCR Web Portal (`app.cpcbccr.com`) & WAQI (`api.waqi.info`)
- **CPCB CCR:** Uses undocumented internal XHR endpoints with changing tokens/anti-bot checks; unsuitable for stable automated ingestion.
- **WAQI / AQICN:** Free token is restricted to personal/educational/non-commercial use, **prohibits caching/redistribution of archived data**, and mixes US-EPA AQI index encoding with raw concentration feeds.

---

## 3. Mumbai Station Coverage

OpenAQ v3 and CPCB both cover the Mumbai CAAQMS network operated by CPCB, MPCB, and IITM, including:
- `Chakala-Andheri East, Mumbai - IITM`
- `Vile Parle West, Mumbai - MPCB`
- `Malad West, Mumbai - IITM`
- Additional nearby Mumbai stations for future fallback/expansion: `Mindspace-Malad West, Mumbai - MPCB`, `Bandra Kurla Complex (BKC)`, `Sion`, `Worli`, `Colaba`, `Chembur`, `Kandivali West (BMC)`, `IIT Mumbai Campus (Powai)`, `CSIA`.

---

## 4. Timestamp and Freshness Analysis

- **OpenAQ v3:** Returns standardized ISO-8601 `datetime.utc` and `datetime.local` fields, which map deterministically to `Asia/Kolkata` (`+05:30`) via `src.contracts.parse_ist_timestamp()`. Typical upstream CPCB-to-OpenAQ latency is **1–4 hours**, subject to CPCB portal uptime and station outages.
- **Live Freshness Caveat:** Because `.env` currently contains only `XKDR_API_KEY` (no `OPENAQ_API_KEY`), live `datetimeLast` freshness for `site_5102`, `site_5106`, and `site_5399` in OpenAQ v3 **could not be directly probed** in this read-only evaluation and remains to be verified once an `OPENAQ_API_KEY` is provisioned.
- **Historical Dropout Context:** Both XKDR `/v1/stations` (`2026-12-08`) and `docs/production_forecasting_architecture.md` confirm `site_5102` stopped reporting in XKDR after `2025-09-01` and `site_5106` after `2025-08-30`. Any live source must still be checked for whether those two stations resumed reporting in 2026 or remain offline.

---

## 5. Station Mapping Assessment

Comparison against `config/stations.json` coordinates using Haversine distance:

| ERR Station ID | ERR Coordinates (`config/stations.json`) | External Station Name (CPCB / OpenAQ) | External Coordinates | Haversine Distance | Mapping Confidence & Notes |
|---|---|---|---|---:|---|
| `site_5102` | `19.19709, 72.82204` | `Malad West, Mumbai - IITM` | `19.19709, 72.82204` | **0.000 km** | **High (Exact):** Identical CPCB/IITM station. |
| `site_5102` *(backup)* | `19.19709, 72.82204` | `Mindspace-Malad West, Mumbai - MPCB` | `~19.1868, 72.8339` | **1.691 km** | **Low/Moderate (Proxy only):** Distinct MPCB station; do not silently alias to `site_5102` without model/bias validation. |
| `site_5106` | `19.10861, 72.83622` | `Vile Parle West, Mumbai - MPCB` | `19.1086, 72.8362` | **0.002 km** | **High (Exact):** Identical CPCB/MPCB station. |
| `site_5399` | `19.11074, 72.86084` | `Chakala-Andheri East, Mumbai - IITM` | `19.1111, 72.8567` | **0.437 km** | **High (Exact):** Same IITM station; minor coordinate precision update (`cpcb_portal_2026-11-23` vs older registry). |

---

## 6. Recommended Source or Combination

- **Recommended Primary Live AQ Source:** **OpenAQ API v3** (`api.openaq.org/v3`) using `X-API-Key`, querying hourly `PM2.5` and `PM10` (`ug/m3`) for the mapped `locations_id` / `sensors_id` of `site_5399`, `site_5106`, and `site_5102`.
- **Recommended Historical / Backfill Source:** **XKDR API** (`airquality.xkdr.org/v1`) for historical multi-year bulk/monthly syncs up to its latest `last_month` export.
- **Not Recommended for ERR Live `ug/m3`:** `data.gov.in` (`3b01bcb8-...`, 24h AQI sub-index only), `app.cpcbccr.com` (fragile internal XHR), `WAQI` (commercial/caching ToS restrictions), and `Open-Meteo AQ` (modelled CAMS, not station observations).

---

## 7. Integration Requirements

Before implementing an OpenAQ v3 adapter alongside `src/ingestion/live_aq_ingest.py`:
1. **Provision `OPENAQ_API_KEY`:** Add `OPENAQ_API_KEY` to `.env` / `.env.example` and optional secret handling in `src/config.py`.
2. **Station & Sensor Registry:** Store verified OpenAQ `locations_id` and `PM2.5`/`PM10` `sensors_id`s in `config/stations.json` after a one-time live `GET /v3/locations` lookup.
3. **Contract Mapping:** Map OpenAQ `datetime.utc` / `datetime.local` through `parse_ist_timestamp()`, set `source="openaq_v3"`, preserve `None` as `NULL`, and upsert into the same `aq_observations` DuckDB schema (`observation_key = station_id|parameter_name|valid_timestamp_ist`).
4. **Rate-Limit Budget:** With `60 req/min`, fetching `/latest` or `/measurements/hourly` for 3 stations × 2 sensors (6 sensor calls/hour) uses `<10%` of the per-minute quota.

---

## 8. Unresolved Risks

1. **Unverified 2026 OpenAQ Freshness:** Without `OPENAQ_API_KEY` in `.env`, actual `datetimeLast` timestamps for `site_5399`, `site_5106`, and `site_5102` in OpenAQ v3 have not yet been empirically confirmed.
2. **Upstream CPCB Portal Outages:** OpenAQ's `1–4h` latency depends on CPCB CAAQMS portal availability; if CPCB blocks or stalls, OpenAQ observations will lag and ERR's `routing_policy.json` reliability downgrade (`stale_aq_observations` / `missing_168h_reference`) must trigger.
3. **Persistent Station Dropouts:** If `site_5102` and `site_5106` remain offline in CPCB/OpenAQ (as observed in XKDR after Aug–Sep 2025), operational forecasting must either serve `site_5399` only or evaluate and calibrate nearby active Mumbai stations (`Mindspace-Malad West`, `BKC`, `Powai`) separately.
