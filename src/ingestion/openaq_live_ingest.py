"""Operational live air quality ingestion adapter for OpenAQ API v3.

Integrates verified OpenAQ v3 hourly measurements into ERR's existing live AQ
DuckDB storage (data/live/aq_observations.duckdb) while enforcing:
- Explicit, non-dynamic station/sensor mappings from config/stations.json
- Disabled status for discontinued stations (site_5106)
- Strict per-sensor freshness checks on actual measurement timestamps
- Parameter (PM2.5, PM10), unit (ug/m3), and IST (+05:30) contract validation
- NULL preservation without zero-filling and traceable rejection logging
- Idempotent single-writer DuckDB upserts and provenance/licensing metadata
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import time
from typing import Any, Callable, Mapping, Sequence
import uuid

import duckdb
import requests

from src.config import AppConfig, StationConfig, load_app_config
from src.contracts import (
    AQObservationRecord,
    ContractValidationError,
    IST,
    format_ist_timestamp,
    parse_ist_timestamp,
)
from src.ingestion.live_aq_ingest import (
    RETRYABLE_STATUS_CODES,
    _parse_numeric_or_none,
    build_observation_key,
    init_live_aq_db,
)

UTC = timezone.utc
NON_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({400, 401, 403, 404, 422})
OPENAQ_UGM3_ALIASES: frozenset[str] = frozenset({"µg/m³", "μg/m³", "ug/m3"})

logger = logging.getLogger(__name__)


class OpenAQIngestionError(RuntimeError):
    """Raised when an unrecoverable OpenAQ API error occurs."""


@dataclass(frozen=True)
class SensorFreshnessSummary:
    station_id: str
    parameter_name: str
    location_id: int
    sensor_id: int
    enabled: bool
    freshness_status: str
    newest_measurement_ist: str | None
    data_age_hours: float | None
    rows_received: int
    rows_accepted: int
    rows_rejected: int
    truncated: bool
    notes: str | None = None


@dataclass(frozen=True)
class OpenAQRunResult:
    run_id: str
    requested_at_ist: str
    ingested_at_ist: str
    response_status: str
    station_coverage_complete: bool
    stations_expected: tuple[str, ...]
    stations_observed: tuple[str, ...]
    missing_stations: tuple[str, ...]
    disabled_stations: tuple[str, ...]
    stale_stations: tuple[str, ...]
    records_received: int
    records_accepted: int
    records_rejected: int
    records_inserted: int
    records_updated: int
    records_deduplicated: int
    truncated: bool
    sensor_summaries: tuple[SensorFreshnessSummary, ...]
    error_message: str | None


def normalize_openaq_parameter(raw_param: Any) -> str:
    val = str(raw_param or "").strip().lower()
    if val in ("pm25", "pm2.5"):
        return "PM2.5"
    if val == "pm10":
        return "PM10"
    raise ContractValidationError(f"Unsupported OpenAQ parameter: {raw_param!r}")


def normalize_openaq_unit(raw_unit: Any) -> str:
    unit_str = str(raw_unit or "").strip()
    if unit_str in OPENAQ_UGM3_ALIASES:
        return "ug/m3"
    raise ContractValidationError(f"Unsupported OpenAQ unit: {raw_unit!r}")


def _extract_openaq_timestamp(row: Mapping[str, Any]) -> str | None:
    period = row.get("period")
    if isinstance(period, Mapping):
        dt_from = period.get("datetimeFrom")
        if isinstance(dt_from, Mapping):
            if dt_from.get("utc"):
                return str(dt_from["utc"])
            if dt_from.get("local"):
                return str(dt_from["local"])
    dt_obj = row.get("datetime")
    if isinstance(dt_obj, Mapping):
        if dt_obj.get("utc"):
            return str(dt_obj["utc"])
        if dt_obj.get("local"):
            return str(dt_obj["local"])
    return None


def _fetch_openaq_sensor_hourly(
    *,
    session: requests.Session,
    base_url: str,
    api_key: str,
    sensor_id: int,
    dt_from_utc: datetime,
    dt_to_utc: datetime,
    timeout_sec: int,
    max_pages: int,
    limit: int,
    max_retries: int,
    retry_backoff_sec: float,
    sleep_fn: Callable[[float], None],
) -> tuple[int, list[dict[str, Any]], bool]:
    url = f"{base_url.rstrip('/')}/sensors/{sensor_id}/measurements/hourly"
    headers = {"X-API-Key": api_key}
    all_rows: list[dict[str, Any]] = []
    last_status = 200
    truncated = False

    for page in range(1, max_pages + 1):
        params = {
            "datetime_from": dt_from_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "datetime_to": dt_to_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "limit": limit,
            "page": page,
        }
        page_rows: list[dict[str, Any]] | None = None
        last_exc: Exception | None = None

        for attempt in range(max_retries + 1):
            try:
                resp = session.get(url, headers=headers, params=params, timeout=timeout_sec)
                last_status = resp.status_code

                if last_status in RETRYABLE_STATUS_CODES and attempt < max_retries:
                    retry_after = resp.headers.get("Retry-After") or resp.headers.get(
                        "X-Ratelimit-Reset"
                    )
                    delay = (
                        float(retry_after)
                        if retry_after and retry_after.replace(".", "", 1).isdigit()
                        else retry_backoff_sec * (2**attempt)
                    )
                    sleep_fn(delay)
                    continue

                if last_status in NON_RETRYABLE_STATUS_CODES or last_status >= 400:
                    body_preview = (resp.text or "")[:300]
                    raise OpenAQIngestionError(
                        f"OpenAQ API HTTP {last_status} for sensor {sensor_id}: {body_preview}"
                    )

                payload = resp.json()
                if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                    raise OpenAQIngestionError(
                        f"Unexpected OpenAQ JSON payload for sensor {sensor_id}: missing 'results' list."
                    )
                page_rows = payload["results"]

                rem = resp.headers.get("X-Ratelimit-Remaining")
                if rem is not None and rem.isdigit() and int(rem) <= 2:
                    reset_hdr = resp.headers.get("X-Ratelimit-Reset")
                    if reset_hdr and reset_hdr.replace(".", "", 1).isdigit():
                        sleep_fn(min(float(reset_hdr), 5.0))
                break

            except requests.exceptions.RequestException as exc:
                last_exc = exc
                if attempt < max_retries:
                    sleep_fn(retry_backoff_sec * (2**attempt))
                    continue
                raise OpenAQIngestionError(
                    f"OpenAQ API request failed for sensor {sensor_id}: {exc}"
                ) from exc
            except ValueError as exc:
                raise OpenAQIngestionError(
                    f"Invalid JSON from OpenAQ API for sensor {sensor_id}: {exc}"
                ) from exc

        if page_rows is None:
            raise OpenAQIngestionError(
                f"OpenAQ API exhausted retries for sensor {sensor_id}: {last_exc}"
            )

        all_rows.extend(page_rows)
        if len(page_rows) < limit:
            break
        if page == max_pages:
            truncated = True

    return last_status, all_rows, truncated


def _classify_freshness(
    newest_ts_ist: datetime | None,
    current_ist: datetime,
    stale_after_hours: int,
    offline_after_hours: int,
) -> tuple[str, float | None]:
    if newest_ts_ist is None:
        return "offline", None
    age_hours = round((current_ist - newest_ts_ist).total_seconds() / 3600.0, 2)
    if age_hours <= stale_after_hours:
        return "fresh", age_hours
    if age_hours <= offline_after_hours:
        return "stale", age_hours
    return "offline", age_hours


def ingest_openaq_live_aq(
    config: AppConfig,
    *,
    lookback_hours: int = 72,
    station_ids: Sequence[str] | None = None,
    allow_stale: bool = False,
    limit: int = 1000,
    max_retries: int = 3,
    retry_backoff_sec: float = 1.0,
    session: requests.Session | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_ist: datetime | None = None,
) -> OpenAQRunResult:
    """Execute one idempotent OpenAQ v3 hourly AQ ingestion cycle into DuckDB."""
    if not config.openaq_api_key:
        raise OpenAQIngestionError("OPENAQ_API_KEY is required for OpenAQ live AQ ingestion.")
    if not config.openaq_source:
        raise OpenAQIngestionError("openaq_source configuration is missing from settings.json.")
    if lookback_hours <= 0:
        raise ValueError("lookback_hours must be positive.")

    current_ist = parse_ist_timestamp(now_ist or datetime.now(tz=IST))
    dt_to_utc = current_ist.astimezone(UTC)
    dt_from_utc = dt_to_utc - timedelta(hours=lookback_hours)

    target_stations: tuple[str, ...] = tuple(
        station_ids if station_ids is not None else [s.station_id for s in config.stations]
    )
    station_map: dict[str, StationConfig] = {s.station_id: s for s in config.stations}
    for sid in target_stations:
        if sid not in station_map:
            raise ValueError(f"Requested unknown station_id: {sid}")

    base_url = str(config.openaq_source["base_url"])
    timeout_sec = int(config.openaq_source.get("timeout_sec", 30))
    max_pages = int(config.openaq_source.get("max_pages", 10))
    parameters = tuple(config.openaq_source["parameters"])
    stale_after_hours = int(config.freshness_thresholds["aq_stale_after_hours"])
    offline_after_hours = int(config.freshness_thresholds["aq_offline_after_hours"])

    run_id = uuid.uuid4().hex
    requested_at_ist = format_ist_timestamp(current_ist)
    request_params_meta = {
        "source": "openaq_v3",
        "stations": list(target_stations),
        "parameters": list(parameters),
        "datetime_from_utc": dt_from_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "datetime_to_utc": dt_to_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "lookback_hours": lookback_hours,
        "allow_stale": allow_stale,
    }

    db_path: Path = config.storage["live_aq_db"]
    db_path.parent.mkdir(parents=True, exist_ok=True)

    accepted_by_key: dict[str, AQObservationRecord] = {}
    rejections: list[tuple[str, str, str, str | None, str | None, str | None, str, str]] = []
    freshness_rows: list[tuple[Any, ...]] = []
    sensor_summaries: list[SensorFreshnessSummary] = []

    disabled_stations: list[str] = []
    stale_stations: set[str] = set()
    sensor_errors: list[str] = []

    total_received = 0
    deduplicated_count = 0
    any_truncated = False

    close_session = session is None
    active_session = session or requests.Session()
    ingested_dt = parse_ist_timestamp(now_ist or datetime.now(tz=IST))
    ingested_at_ist = format_ist_timestamp(ingested_dt)

    try:
        for sid in target_stations:
            st = station_map[sid]
            if st.openaq is None:
                raise OpenAQIngestionError(f"Station {sid} has no openaq configuration.")

            oa = st.openaq
            if not oa.enabled:
                disabled_stations.append(sid)
                for param in parameters:
                    sensor_id = oa.sensors[param]
                    sensor_summaries.append(
                        SensorFreshnessSummary(
                            station_id=sid,
                            parameter_name=param,
                            location_id=oa.location_id,
                            sensor_id=sensor_id,
                            enabled=False,
                            freshness_status="disabled",
                            newest_measurement_ist=None,
                            data_age_hours=None,
                            rows_received=0,
                            rows_accepted=0,
                            rows_rejected=0,
                            truncated=False,
                            notes=oa.disabled_reason or "disabled_in_config",
                        )
                    )
                    freshness_rows.append(
                        (
                            f"openaq_v3|{sid}|{param}",
                            sid,
                            param,
                            "openaq_v3",
                            str(oa.location_id),
                            str(sensor_id),
                            False,
                            "disabled",
                            None,
                            None,
                            ingested_at_ist,
                            run_id,
                            oa.disabled_reason or "disabled_in_config",
                        )
                    )
                continue

            for param in parameters:
                sensor_id = oa.sensors[param]
                try:
                    _status, raw_rows, sensor_truncated = _fetch_openaq_sensor_hourly(
                        session=active_session,
                        base_url=base_url,
                        api_key=config.openaq_api_key,
                        sensor_id=sensor_id,
                        dt_from_utc=dt_from_utc,
                        dt_to_utc=dt_to_utc,
                        timeout_sec=timeout_sec,
                        max_pages=max_pages,
                        limit=limit,
                        max_retries=max_retries,
                        retry_backoff_sec=retry_backoff_sec,
                        sleep_fn=sleep_fn,
                    )
                except OpenAQIngestionError as exc:
                    err_msg = str(exc)
                    sensor_errors.append(err_msg)
                    sensor_summaries.append(
                        SensorFreshnessSummary(
                            station_id=sid,
                            parameter_name=param,
                            location_id=oa.location_id,
                            sensor_id=sensor_id,
                            enabled=True,
                            freshness_status="error",
                            newest_measurement_ist=None,
                            data_age_hours=None,
                            rows_received=0,
                            rows_accepted=0,
                            rows_rejected=0,
                            truncated=False,
                            notes=err_msg[:300],
                        )
                    )
                    freshness_rows.append(
                        (
                            f"openaq_v3|{sid}|{param}",
                            sid,
                            param,
                            "openaq_v3",
                            str(oa.location_id),
                            str(sensor_id),
                            True,
                            "error",
                            None,
                            None,
                            ingested_at_ist,
                            run_id,
                            err_msg[:300],
                        )
                    )
                    continue

                any_truncated = any_truncated or sensor_truncated
                total_received += len(raw_rows)
                sensor_accepted_by_key: dict[str, AQObservationRecord] = {}
                sensor_rejected = 0
                newest_ts_ist: datetime | None = None

                for row in raw_rows:
                    if not isinstance(row, Mapping):
                        sensor_rejected += 1
                        rejections.append(
                            (
                                uuid.uuid4().hex,
                                run_id,
                                ingested_at_ist,
                                sid,
                                param,
                                None,
                                "invalid_row_type",
                                json.dumps({"raw": str(row)}),
                            )
                        )
                        continue

                    raw_ts = _extract_openaq_timestamp(row)
                    param_obj = row.get("parameter") if isinstance(row.get("parameter"), Mapping) else {}
                    raw_param_name = param_obj.get("name") or param
                    raw_unit = param_obj.get("units")
                    rejection_reason: str | None = None
                    record: AQObservationRecord | None = None

                    if raw_ts is None:
                        rejection_reason = "missing_timestamp"
                    else:
                        try:
                            parsed_ts = parse_ist_timestamp(raw_ts, assume_ist=False)
                        except ContractValidationError as exc:
                            rejection_reason = f"invalid_timestamp:{exc}"
                        else:
                            try:
                                norm_param = normalize_openaq_parameter(raw_param_name)
                                if norm_param != param:
                                    raise ContractValidationError(
                                        f"Parameter mismatch: expected {param}, got {norm_param}"
                                    )
                                norm_unit = normalize_openaq_unit(raw_unit)
                                parsed_val = _parse_numeric_or_none(row.get("value"))
                                record = AQObservationRecord(
                                    station_id=sid,
                                    parameter_name=norm_param,
                                    valid_timestamp_ist=parsed_ts,
                                    value=parsed_val,
                                    unit=norm_unit,
                                    source="openaq_v3",
                                    ingested_at_ist=ingested_dt,
                                    qa_category="unscreened",
                                    is_training_target_valid=False,
                                    is_primary_training_eligible=False,
                                    source_location_id=str(oa.location_id),
                                    source_sensor_id=str(sensor_id),
                                    source_timestamp_raw=raw_ts,
                                    source_owner=oa.owner,
                                    source_provider=oa.provider,
                                    license_status=oa.license_status,
                                )
                            except (ContractValidationError, ValueError) as exc:
                                rejection_reason = f"validation_failed:{exc}"

                    if rejection_reason is not None or record is None:
                        sensor_rejected += 1
                        rejections.append(
                            (
                                uuid.uuid4().hex,
                                run_id,
                                ingested_at_ist,
                                sid,
                                param,
                                raw_ts,
                                rejection_reason or "unknown_rejection",
                                json.dumps(dict(row), default=str),
                            )
                        )
                        continue

                    if newest_ts_ist is None or record.valid_timestamp_ist > newest_ts_ist:
                        newest_ts_ist = record.valid_timestamp_ist

                    obs_key = build_observation_key(
                        record.station_id, record.parameter_name, record.valid_timestamp_ist
                    )
                    if obs_key in sensor_accepted_by_key:
                        deduplicated_count += 1
                    sensor_accepted_by_key[obs_key] = record

                freshness_status, age_hours = _classify_freshness(
                    newest_ts_ist, current_ist, stale_after_hours, offline_after_hours
                )
                newest_str = format_ist_timestamp(newest_ts_ist) if newest_ts_ist else None

                # Operational safeguard: never persist stale or offline sensor observations as current
                if freshness_status != "fresh" and not allow_stale:
                    if freshness_status == "stale":
                        stale_stations.add(sid)
                    if sensor_accepted_by_key:
                        sensor_rejected += len(sensor_accepted_by_key)
                        rejections.append(
                            (
                                uuid.uuid4().hex,
                                run_id,
                                ingested_at_ist,
                                sid,
                                param,
                                newest_str,
                                f"excluded_{freshness_status}_sensor:age_hours={age_hours}",
                                json.dumps(
                                    {
                                        "sensor_id": sensor_id,
                                        "location_id": oa.location_id,
                                        "excluded_rows": len(sensor_accepted_by_key),
                                        "newest_measurement_ist": newest_str,
                                        "data_age_hours": age_hours,
                                    }
                                ),
                            )
                        )
                    persisted_count = 0
                else:
                    accepted_by_key.update(sensor_accepted_by_key)
                    persisted_count = len(sensor_accepted_by_key)

                sensor_summaries.append(
                    SensorFreshnessSummary(
                        station_id=sid,
                        parameter_name=param,
                        location_id=oa.location_id,
                        sensor_id=sensor_id,
                        enabled=True,
                        freshness_status=freshness_status,
                        newest_measurement_ist=newest_str,
                        data_age_hours=age_hours,
                        rows_received=len(raw_rows),
                        rows_accepted=persisted_count,
                        rows_rejected=sensor_rejected,
                        truncated=sensor_truncated,
                        notes=None,
                    )
                )
                freshness_rows.append(
                    (
                        f"openaq_v3|{sid}|{param}",
                        sid,
                        param,
                        "openaq_v3",
                        str(oa.location_id),
                        str(sensor_id),
                        True,
                        freshness_status,
                        newest_str,
                        age_hours,
                        ingested_at_ist,
                        run_id,
                        None,
                    )
                )
    finally:
        if close_session:
            active_session.close()

    observed_stations = tuple(sorted({rec.station_id for rec in accepted_by_key.values()}))
    missing_stations = tuple(sid for sid in target_stations if sid not in set(observed_stations))
    station_coverage_complete = len(missing_stations) == 0 and not sensor_errors
    error_message = "; ".join(sensor_errors) if sensor_errors else None

    if sensor_errors and not accepted_by_key:
        response_status = "failed"
    elif not accepted_by_key and total_received == 0 and not disabled_stations:
        response_status = "empty"
    elif not station_coverage_complete or any_truncated or rejections or sensor_errors:
        response_status = "partial_success"
    else:
        response_status = "success"

    inserted_count = 0
    updated_count = 0

    conn = duckdb.connect(str(db_path))
    try:
        init_live_aq_db(conn)
        conn.execute("BEGIN TRANSACTION;")
        try:
            if accepted_by_key:
                keys = list(accepted_by_key.keys())
                placeholders = ", ".join(["?"] * len(keys))
                existing_rows = conn.execute(
                    f"SELECT observation_key FROM aq_observations WHERE observation_key IN ({placeholders});",
                    keys,
                ).fetchall()
                existing_keys = {r[0] for r in existing_rows}
                updated_count = len(existing_keys)
                inserted_count = len(keys) - updated_count

                obs_params = [
                    (
                        obs_key,
                        rec.station_id,
                        rec.parameter_name,
                        format_ist_timestamp(rec.valid_timestamp_ist),
                        rec.value,
                        rec.value,
                        rec.unit,
                        rec.source,
                        rec.qa_category,
                        rec.is_training_target_valid,
                        rec.is_primary_training_eligible,
                        None,
                        requested_at_ist,
                        ingested_at_ist,
                        run_id,
                        rec.source_location_id,
                        rec.source_sensor_id,
                        rec.source_timestamp_raw,
                        rec.source_owner,
                        rec.source_provider,
                        rec.license_status,
                    )
                    for obs_key, rec in accepted_by_key.items()
                ]
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO aq_observations (
                        observation_key,
                        station_id,
                        parameter_name,
                        valid_timestamp_ist,
                        value,
                        raw_value,
                        unit,
                        source,
                        qa_category,
                        is_training_target_valid,
                        is_primary_training_eligible,
                        sample_count,
                        requested_at_ist,
                        ingested_at_ist,
                        run_id,
                        source_location_id,
                        source_sensor_id,
                        source_timestamp_raw,
                        source_owner,
                        source_provider,
                        license_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    obs_params,
                )

            if freshness_rows:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO aq_sensor_freshness (
                        sensor_key,
                        station_id,
                        parameter_name,
                        source,
                        source_location_id,
                        source_sensor_id,
                        enabled,
                        freshness_status,
                        newest_measurement_ist,
                        data_age_hours,
                        checked_at_ist,
                        run_id,
                        notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    freshness_rows,
                )

            if rejections:
                conn.executemany(
                    """
                    INSERT INTO aq_ingestion_rejections (
                        rejection_id,
                        run_id,
                        rejected_at_ist,
                        station_id,
                        parameter_name,
                        raw_timestamp,
                        rejection_reason,
                        raw_payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    rejections,
                )

            conn.execute(
                """
                INSERT INTO aq_ingestion_runs (
                    run_id,
                    requested_at_ist,
                    ingested_at_ist,
                    request_params_json,
                    http_status,
                    response_status,
                    station_coverage_complete,
                    stations_expected_json,
                    stations_observed_json,
                    missing_stations_json,
                    records_received,
                    records_accepted,
                    records_rejected,
                    records_inserted,
                    records_updated,
                    records_deduplicated,
                    truncated,
                    error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                [
                    run_id,
                    requested_at_ist,
                    ingested_at_ist,
                    json.dumps(request_params_meta),
                    None if sensor_errors else 200,
                    response_status,
                    station_coverage_complete,
                    json.dumps(list(target_stations)),
                    json.dumps(list(observed_stations)),
                    json.dumps(list(missing_stations)),
                    total_received,
                    len(accepted_by_key),
                    len(rejections),
                    inserted_count,
                    updated_count,
                    deduplicated_count,
                    any_truncated,
                    error_message,
                ],
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
    finally:
        conn.close()

    return OpenAQRunResult(
        run_id=run_id,
        requested_at_ist=requested_at_ist,
        ingested_at_ist=ingested_at_ist,
        response_status=response_status,
        station_coverage_complete=station_coverage_complete,
        stations_expected=target_stations,
        stations_observed=observed_stations,
        missing_stations=missing_stations,
        disabled_stations=tuple(disabled_stations),
        stale_stations=tuple(sorted(stale_stations)),
        records_received=total_received,
        records_accepted=len(accepted_by_key),
        records_rejected=len(rejections),
        records_inserted=inserted_count,
        records_updated=updated_count,
        records_deduplicated=deduplicated_count,
        truncated=any_truncated,
        sensor_summaries=tuple(sensor_summaries),
        error_message=error_message,
    )


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run one live OpenAQ v3 hourly AQ ingestion cycle into DuckDB."
    )
    parser.add_argument("--lookback-hours", type=int, default=72)
    parser.add_argument("--allow-stale", action="store_true")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    cfg = load_app_config(require_secrets=False, require_openaq_secret=True)
    logging.basicConfig(level=getattr(logging, cfg.logging["level"], logging.INFO))
    res = ingest_openaq_live_aq(
        cfg, lookback_hours=args.lookback_hours, allow_stale=args.allow_stale
    )
    print(
        json.dumps(
            {
                "run_id": res.run_id,
                "requested_at_ist": res.requested_at_ist,
                "ingested_at_ist": res.ingested_at_ist,
                "response_status": res.response_status,
                "station_coverage_complete": res.station_coverage_complete,
                "stations_observed": list(res.stations_observed),
                "missing_stations": list(res.missing_stations),
                "disabled_stations": list(res.disabled_stations),
                "stale_stations": list(res.stale_stations),
                "records_received": res.records_received,
                "records_accepted": res.records_accepted,
                "records_rejected": res.records_rejected,
                "records_inserted": res.records_inserted,
                "records_updated": res.records_updated,
                "records_deduplicated": res.records_deduplicated,
                "truncated": res.truncated,
                "sensors": [
                    {
                        "station_id": s.station_id,
                        "parameter_name": s.parameter_name,
                        "sensor_id": s.sensor_id,
                        "freshness_status": s.freshness_status,
                        "data_age_hours": s.data_age_hours,
                        "rows_accepted": s.rows_accepted,
                    }
                    for s in res.sensor_summaries
                ],
                "error_message": res.error_message,
            },
            indent=2,
        )
    )
    return 1 if res.response_status == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
