# ERR — OpenAQ API v3 Operational Source Verification

**Verification Timestamp (IST):** `2026-12-09T10:07:41+05:30`  
**Base URL:** `https://api.openaq.org/v3`  
**Scope:** Read-only verification of connectivity, station/sensor mappings, 7-day and 30-day `PM2.5`/`PM10` measurements, freshness, and licensing for ERR's three registered Mumbai stations (`config/stations.json`).

---

## 1. API Connectivity and Authentication Result

- **Authentication:** `OPENAQ_API_KEY` loaded from `.env` via `X-API-Key` header (never printed or logged).
- **Minimal Authenticated Probe (`GET /v3/locations?iso=IN&limit=1`):**
  - **HTTP Status:** `200 OK`
  - **Duration:** `1380.1 ms`
  - **Response Structure:** Top-level keys `["meta", "results"]` (`meta.name = "openaq-api"`, `page = 1`, `limit = 1`, `found = ">1"`).
  - **Rate-Limit Headers:** `X-Ratelimit-Limit: 60`, `X-Ratelimit-Used: 1`, `X-Ratelimit-Remaining: 59`, `X-Ratelimit-Reset: 60` (60 requests/minute).
- **Error Handling Verification:** Separate handling for `401` (confirmed via earlier unauthenticated probe), `403`, `404`, `422`, and `429` was implemented in the read-only verification utility; all `43` authenticated discovery/measurement requests succeeded with `HTTP 200` and zero `429` throttling when paced below the 60 req/min window.

---

## 2. Station-to-Location Mapping Table

Authoritative reference coordinates from `config/stations.json` were searched across `1 km`, `3 km`, and `5 km` radii:

| ERR Station | ERR Coordinates | Match Type | OpenAQ Location ID | OpenAQ Name | OpenAQ Coordinates | Distance | Owner / Provider |
|---|---|---|---|---|---|---:|---|
| `site_5102` (Malad West) | `19.19709, 72.82204` | **Exact** | `11611` | `Malad West, Mumbai - IITM` | `19.19709, 72.82204` | **0.000 km** | Indian Institute of Tropical Meteorology / `CPCB` |
| `site_5102` *(nearby proxy)* | `19.19709, 72.82204` | Proxy only | `3409479` | `Mindspace-Malad West, Mumbai - MPCB` | `19.1878657, 72.8304069` | `1.351 km` | Maharashtra Pollution Control Board / `CPCB` |
| `site_5106` (Vile Parle West) | `19.10861, 72.83622` | **Exact** | `6987` | `Vile Parle West, Mumbai - MPCB` | `19.10861, 72.83622` | **0.000 km** | Maharashtra Pollution Control Board / `CPCB` |
| `site_5106` *(nearest within 3 km)* | `19.10861, 72.83622` | Distinct station (`site_5399`) | `12024` | `Chakala-Andheri East, Mumbai - IITM` | `19.11074, 72.86084` | `2.598 km` | Indian Institute of Tropical Meteorology / `CPCB` |
| `site_5399` (Chakala-Andheri East) | `19.11074, 72.86084` | **Exact** | `12024` | `Chakala-Andheri East, Mumbai - IITM` | `19.11074, 72.86084` | **0.000 km** | Indian Institute of Tropical Meteorology / `CPCB` |
| `site_5399` *(nearby proxy)* | `19.11074, 72.86084` | Proxy only | `6948` | `Chhatrapati Shivaji Intl. Airport (T2), Mumbai - MPCB` | `19.10078, 72.87462` | `1.823 km` | Maharashtra Pollution Control Board / `CPCB` |

**Note on `site_5399` and `site_5102` distances:** OpenAQ v3 stores the updated CPCB coordinates for `loc=12024` (`19.11074, 72.86084`), matching `config/stations.json` at `0.000 km` (unlike older static CPCB registries that had a `0.437 km` offset). Nearby `Mindspace-Malad West` (`loc=3409479`, `1.351 km`) is a distinct MPCB station and is **not** aliased to `site_5102`.

---

## 3. PM2.5 and PM10 Sensor Availability Table

Each exact-match OpenAQ location contains both legacy (`2022`) and current (`2026`) sensor IDs under `Government Monitor` instruments:

| ERR Station | OpenAQ Loc ID | Parameter | Active 2026 Sensor ID | Legacy 2022 Sensor ID | Units | Status |
|---|---|---|---|---|---|---|
| `site_5102` | `11611` | `PM2.5` (`pm25`) | `12236426` | `39454` | `µg/m³` | **Operational** (intermittent gaps) |
| `site_5102` | `11611` | `PM10` (`pm10`) | `12236425` | `39455` | `µg/m³` | **Operational** (intermittent gaps) |
| `site_5106` | `6987` | `PM2.5` (`pm25`) | `12235851` | `20251` | `µg/m³` | **Discontinued / Stale** (last seen May 2026) |
| `site_5106` | `6987` | `PM10` (`pm10`) | `12235850` | `20243` | `µg/m³` | **Discontinued / Stale** (last seen May 2026) |
| `site_5399` | `12024` | `PM2.5` (`pm25`) | `12442196` | `40571` | `µg/m³` | **Operational** (lagging `16.13h` at check) |
| `site_5399` | `12024` | `PM10` (`pm10`) | `12442195` | `40572` | `µg/m³` | **Operational** (lagging `14.13h` at check) |

---

## 4. Latest Measurement Timestamps (`Asia/Kolkata`)

Comparison of sensor metadata `datetimeLast` against actual retrieved `/measurements/hourly` and `/measurements` (original 15-min) timestamps (fetched `2026-12-09 10:07–10:08 IST`):

| ERR Station | Sensor ID (`Param`) | Metadata `datetimeLast` (IST) | Newest Original Measurement (IST) | Newest Hourly Measurement (IST) | Metadata vs Measurement Alignment |
|---|---|---|---|---|---|
| `site_5102` | `12236426` (`PM2.5`) | `2026-12-09T08:45:00+05:30` | `2026-12-09T08:30:00+05:30` *(15m period start)* | `2026-12-09T08:00:00+05:30` | **Aligned** (`08:30–08:45` 15m interval) |
| `site_5102` | `12236425` (`PM10`) | `2026-12-09T08:45:00+05:30` | `2026-12-09T08:30:00+05:30` *(15m period start)* | `2026-12-09T08:00:00+05:30` | **Aligned** (`08:30–08:45` 15m interval) |
| `site_5106` | `12235851` (`PM2.5`) | `2026-05-30T15:00:00+05:30` | *None in 7d* | *None in 30d* | **Aligned** (stale since May 2026) |
| `site_5106` | `12235850` (`PM10`) | `2026-05-21T01:15:00+05:30` | *None in 7d* | *None in 30d* | **Aligned** (stale since May 2026) |
| `site_5399` | `12442196` (`PM2.5`) | `2026-12-08T18:30:00+05:30` | `2026-12-08T18:15:00+05:30` *(15m period start)* | `2026-12-08T18:00:00+05:30` | **Aligned** (location meta showed `08:45` from other sensors, NOT `PM2.5`) |
| `site_5399` | `12442195` (`PM10`) | `2026-12-08T20:30:00+05:30` | `2026-12-08T20:15:00+05:30` *(15m period start)* | `2026-12-08T20:00:00+05:30` | **Aligned** (location meta showed `08:45` from other sensors, NOT `PM10`) |

All timestamps carry explicit UTC (`Z`) and local (`+05:30`) ISO-8601 offsets and convert cleanly to `Asia/Kolkata`.

---

## 5. 7-Day and 30-Day Coverage Statistics

| Station (`Sensor`) | 30d Hourly (`720h` exp) | 30d Missing | 7d Hourly (`168h` exp) | 7d Missing | 7d Original (`15m`) | Nulls / Duplicates | Max Flatline Run |
|---|---:|---:|---:|---:|---:|---:|---:|
| `site_5102` `PM2.5` (`12236426`) | `625` (**`86.81%`**) | `95` | `119` (**`70.83%`**) | `49` | `409` (`15m` cadence) | `0` / `0` | `2` (30d hr), `3` (7d 15m) |
| `site_5102` `PM10` (`12236425`) | `631` (**`87.64%`**) | `89` | `117` (**`69.64%`**) | `51` | `404` (`15m` cadence) | `0` / `0` | `3` (30d hr), `7` (7d 15m = `1.75h`) |
| `site_5106` `PM2.5` (`12235851`) | `0` (**`0.00%`**) | `720` | `0` (**`0.00%`**) | `168` | `0` | `0` / `0` | `0` |
| `site_5106` `PM10` (`12235850`) | `0` (**`0.00%`**) | `720` | `0` (**`0.00%`**) | `168` | `0` | `0` / `0` | `0` |
| `site_5399` `PM2.5` (`12442196`) | `627` (**`87.08%`**) | `93` | `125` (**`74.40%`**) | `43` | `445` (`15m` cadence) | `0` / `0` | `2` (30d hr), `4` (7d 15m = `1h`) |
| `site_5399` `PM10` (`12442195`) | `622` (**`86.39%`**) | `98` | `125` (**`74.40%`**) | `43` | `441` (`15m` cadence) | `0` / `0` | `2` (30d hr), `3` (7d 15m) |

All retrieved rows for active sensors reported units strictly as `µg/m³` with zero duplicates and zero nulls (missing hours are omitted rather than null-padded). Multi-hour outages occurred in the last 7 days (up to `37h` on `site_5102` and `21h` on `site_5399`).

---

## 6. Freshness and Reporting-Delay Analysis

- **Current Data Age (`now_ist = 2026-12-09 10:07–10:08 IST`):**
  - `site_5102` (`PM2.5` & `PM10`): **`1.63h`** (original 15-min) / **`2.13h`** (hourly aggregate) — **fresh and operational**.
  - `site_5399` (`PM2.5` & `PM10`): **`15.88h` / `13.88h`** (original 15-min) / **`16.13h` / `14.13h`** (hourly aggregate) — **operational over 30d, but currently lagging `>12h`**.
  - `site_5106` (`PM2.5` & `PM10`): **`>4,600h`** (May 2026) — **discontinued / offline**.
- **Reporting Delay Limitation:** OpenAQ measurement objects include `period.datetimeFrom` and `period.datetimeTo` (`utc`/`local`), **not** an ingestion/publication timestamp per observation. Consequently, historical median and maximum reporting delays cannot be calculated retrospectively from `/measurements` responses alone and require continuous polling logs in production.

---

## 7. Coordinates and Mapping Distances

- `site_5102`: `0.000 km` exact match (`19.19709, 72.82204` -> `loc=11611`).
- `site_5106`: `0.000 km` exact match (`19.10861, 72.83622` -> `loc=6987`).
- `site_5399`: `0.000 km` exact match (`19.11074, 72.86084` -> `loc=12024`).

---

## 8. Licensing and Attribution Findings

- **Verified API Metadata:** Every CPCB/MPCB/IITM location inspected (`11611`, `6987`, `12024`, `3409479`, `3409512`, `12044`, `6948`, `6945`, `3409482`) returned **`licenses: null`** in OpenAQ v3's `/locations` payload (by contrast, AirNow `loc=8039` returned `US Public Domain`).
- **Implication for ERR:** Do not assume OpenAQ attaches CC BY 4.0 uniformly to every record. Upstream CPCB open data on `data.gov.in` is published under **GODL – India** (permitting storage, processing, and public display with CPCB attribution), while OpenAQ platform usage requires OpenAQ attribution. For public display/redistribution, ERR should explicitly attribute **both OpenAQ and CPCB / IITM / MPCB** and treat `licenses: null` as an unresolved machine-metadata gap requiring explicit attribution policy.

---

## 9. API Limitations and Failure Cases

1. **Location `datetimeLast` ≠ Pollutant Freshness:** On `loc=12024` (`site_5399`), location-level `datetimeLast` showed `08:45 IST`, while `PM2.5` (`12442196`) had stopped at `18:30 IST` the previous evening. Production ingestion must inspect **per-sensor** timestamps, not location-level timestamps.
2. **Legacy vs Active Sensor IDs:** Each CPCB location contains deprecated `2022` sensor IDs alongside active `2026` sensor IDs; ingestion must select active sensors rather than assuming one sensor per parameter.
3. **Intermittent 7d Outages (`~70%–74%` 7d coverage):** Multi-hour gaps (`21h–37h`) still occur on active stations, so missing `aq_roll_mean_168h` / stale-lag fallback (`config/routing_policy.json`) remains mandatory.
4. **`site_5106` Offline:** `site_5106` has zero recent observations and cannot be served without either marking it `unavailable` or validating a separate proxy model.
5. **`60 req/min` Rate Limit:** Easily respected (`<10 req/hour` for 3 stations × 2 sensors), provided pagination and backoff on `429` are enforced.

---

## 10. Final Recommendation

**`CONDITIONAL`**

OpenAQ API v3 is **verified and viable** as ERR's operational `ug/m3` hourly AQ source for **`site_5102` (Malad West)** and **`site_5399` (Chakala-Andheri East)** (`86.4%–87.6%` 30-day hourly coverage, native `µg/m³`, exact `0.000 km` coordinates), subject to four operational conditions:
1. Track explicit active `sensor_id`s (ignoring legacy 2022 sensors) and check **sensor-level** freshness rather than location-level `datetimeLast`.
2. Mark **`site_5106` (Vile Parle West)** as discontinued/unavailable (`0%` 30d coverage since May 2026) rather than silently proxying it.
3. Enforce ERR's stale-AQ (`3h–24h`) and missing-`168h`-reference reliability downgrades when multi-hour gaps or `14h–16h` lags (as seen on `site_5399`) occur.
4. Include explicit dual attribution (**OpenAQ** + **CPCB / IITM / MPCB**) to cover the `licenses: null` metadata gap on CPCB stations.
