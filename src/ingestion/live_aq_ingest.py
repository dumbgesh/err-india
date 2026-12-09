"""Operational live air quality ingestion from XKDR API into DuckDB.

Phase 2 of the ERR production roadmap:
- Retrieves recent hourly PM2.5 and PM10 observations for configured stations.
- Validates incoming records against src.contracts.AQObservationRecord.
- Preserves raw values, NULLs, and IST (+05:30) semantics without interpolation.
- Persists observations, rejections, and run metadata idempotently in DuckDB.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
import logging
import math
from pathlib import Path
import time
from typing import Any, Callable, Mapping, Sequence
import uuid

import duckdb
import requests

from src.config import AppConfig, load_app_config
from src.contracts import (
    AQObservationRecord,
    ContractValidationError,
    IST,
    format_ist_timestamp,
    parse_ist_timestamp,
)

SCHEMA_VERSION = 1
COMPONENT_NAME = "live_aq_ingestion"
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})

logger = logging.getLogger(__name__)


class LiveAQIngestionError(RuntimeError):
    """Raised when live AQ ingestion fails due to unrecoverable API or storage errors."""


@dataclass(frozen=True)
class IngestionRunResult:
    run_id: str
    requested_at_ist: str
    ingested_at_ist: str
    http_status: int | None
    response_status: str
    station_coverage_complete: bool
    stations_expected: tuple[str, ...]
    stations_observed: tuple[str, ...]
    missing_stations: tuple[str, ...]
    records_received: int
    records_accepted: int
    records_rejected: int
    records_inserted: int
    records_updated: int
    records_deduplicated: int
    truncated: bool
    error_message: str | None


def build_observation_key(
    station_id: str, parameter_name: str, valid_timestamp_ist: datetime
) -> str:
    return f"{station_id}|{parameter_name}|{format_ist_timestamp(valid_timestamp_ist)}"


def init_live_aq_db(conn: duckdb.DuckDBPyConnection) -> None:
    """Create operational AQ DuckDB tables and record schema version if absent."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_metadata (
            component VARCHAR PRIMARY KEY,
            schema_version INTEGER NOT NULL,
            updated_at_ist VARCHAR NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS aq_observations (
            observation_key VARCHAR PRIMARY KEY,
            station_id VARCHAR NOT NULL,
            parameter_name VARCHAR NOT NULL,
            valid_timestamp_ist VARCHAR NOT NULL,
            value DOUBLE,
            raw_value DOUBLE,
            unit VARCHAR NOT NULL,
            source VARCHAR NOT NULL,
            qa_category VARCHAR NOT NULL,
            is_training_target_valid BOOLEAN NOT NULL,
            is_primary_training_eligible BOOLEAN NOT NULL,
            sample_count INTEGER,
            requested_at_ist VARCHAR NOT NULL,
            ingested_at_ist VARCHAR NOT NULL,
            run_id VARCHAR NOT NULL,
            source_location_id VARCHAR,
            source_sensor_id VARCHAR,
            source_timestamp_raw VARCHAR,
            source_owner VARCHAR,
            source_provider VARCHAR,
            license_status VARCHAR
        );
        """
    )
    for col_name, col_type in (
        ("source_location_id", "VARCHAR"),
        ("source_sensor_id", "VARCHAR"),
        ("source_timestamp_raw", "VARCHAR"),
        ("source_owner", "VARCHAR"),
        ("source_provider", "VARCHAR"),
        ("license_status", "VARCHAR"),
    ):
        conn.execute(
            f"ALTER TABLE aq_observations ADD COLUMN IF NOT EXISTS {col_name} {col_type};"
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS aq_sensor_freshness (
            sensor_key VARCHAR PRIMARY KEY,
            station_id VARCHAR NOT NULL,
            parameter_name VARCHAR NOT NULL,
            source VARCHAR NOT NULL,
            source_location_id VARCHAR NOT NULL,
            source_sensor_id VARCHAR NOT NULL,
            enabled BOOLEAN NOT NULL,
            freshness_status VARCHAR NOT NULL,
            newest_measurement_ist VARCHAR,
            data_age_hours DOUBLE,
            checked_at_ist VARCHAR NOT NULL,
            run_id VARCHAR NOT NULL,
            notes VARCHAR
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS aq_ingestion_rejections (
            rejection_id VARCHAR PRIMARY KEY,
            run_id VARCHAR NOT NULL,
            rejected_at_ist VARCHAR NOT NULL,
            station_id VARCHAR,
            parameter_name VARCHAR,
            raw_timestamp VARCHAR,
            rejection_reason VARCHAR NOT NULL,
            raw_payload_json VARCHAR NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS aq_ingestion_runs (
            run_id VARCHAR PRIMARY KEY,
            requested_at_ist VARCHAR NOT NULL,
            ingested_at_ist VARCHAR NOT NULL,
            request_params_json VARCHAR NOT NULL,
            http_status INTEGER,
            response_status VARCHAR NOT NULL,
            station_coverage_complete BOOLEAN NOT NULL,
            stations_expected_json VARCHAR NOT NULL,
            stations_observed_json VARCHAR NOT NULL,
            missing_stations_json VARCHAR NOT NULL,
            records_received INTEGER NOT NULL,
            records_accepted INTEGER NOT NULL,
            records_rejected INTEGER NOT NULL,
            records_inserted INTEGER NOT NULL,
            records_updated INTEGER NOT NULL,
            records_deduplicated INTEGER NOT NULL,
            truncated BOOLEAN NOT NULL,
            error_message VARCHAR
        );
        """
    )
    now_ist = format_ist_timestamp(datetime.now(tz=IST))
    conn.execute(
        """
        INSERT OR REPLACE INTO schema_metadata (component, schema_version, updated_at_ist)
        VALUES (?, ?, ?);
        """,
        [COMPONENT_NAME, SCHEMA_VERSION, now_ist],
    )


def _parse_numeric_or_none(raw_val: Any) -> float | None:
    if raw_val is None:
        return None
    if isinstance(raw_val, bool):
        raise ValueError(f"Boolean is not a valid AQ measurement value: {raw_val!r}")
    try:
        numeric = float(raw_val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Non-numeric AQ measurement value: {raw_val!r}") from exc
    if math.isnan(numeric) or math.isinf(numeric):
        raise ValueError(f"Non-finite AQ measurement value: {raw_val!r}")
    return numeric


def _extract_value_field(row: Mapping[str, Any]) -> Any:
    if "mean" in row:
        return row["mean"]
    if "value" in row:
        return row["value"]
    raise KeyError("Missing 'mean' or 'value' field in XKDR measurement row.")


def _fetch_xkdr_page(
    *,
    session: requests.Session,
    url: str,
    headers: Mapping[str, str],
    params: list[tuple[str, str]],
    timeout_sec: int,
    max_retries: int,
    retry_backoff_sec: float,
    sleep_fn: Callable[[float], None],
) -> tuple[int, list[dict[str, Any]], bool]:
    """Execute one XKDR GET request with bounded retries on transient errors."""
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            response = session.get(
                url,
                headers=headers,
                params=params,
                timeout=timeout_sec,
            )
            status_code = response.status_code
            if status_code in RETRYABLE_STATUS_CODES and attempt < max_retries:
                retry_after = response.headers.get("Retry-After")
                delay = (
                    float(retry_after)
                    if retry_after and retry_after.replace(".", "", 1).isdigit()
                    else retry_backoff_sec * (2**attempt)
                )
                sleep_fn(delay)
                continue

            if status_code >= 400:
                body_preview = (response.text or "")[:300]
                raise LiveAQIngestionError(
                    f"XKDR API HTTP {status_code}: {body_preview}"
                )

            payload = response.json()
            if not isinstance(payload, dict) or "data" not in payload:
                raise LiveAQIngestionError(
                    "Unexpected XKDR API JSON payload: missing 'data' field."
                )
            rows = payload["data"]
            if not isinstance(rows, list):
                raise LiveAQIngestionError(
                    "Unexpected XKDR API JSON payload: 'data' is not a list."
                )
            truncated_hdr = str(response.headers.get("X-Truncated", "")).strip().lower()
            truncated = truncated_hdr == "true"
            return status_code, rows, truncated

        except requests.exceptions.RequestException as exc:
            last_exc = exc
            if attempt < max_retries:
                sleep_fn(retry_backoff_sec * (2**attempt))
                continue
            raise LiveAQIngestionError(f"XKDR API request failed: {exc}") from exc
        except ValueError as exc:
            raise LiveAQIngestionError(f"Invalid JSON from XKDR API: {exc}") from exc

    raise LiveAQIngestionError(f"XKDR API request exhausted retries: {last_exc}")


def _fetch_with_truncation_handling(
    *,
    session: requests.Session,
    url: str,
    headers: Mapping[str, str],
    station_ids: Sequence[str],
    parameters: Sequence[str],
    start_date: date,
    end_date: date,
    timeout_sec: int,
    limit: int | None,
    max_retries: int,
    retry_backoff_sec: float,
    sleep_fn: Callable[[float], None],
    depth: int = 0,
) -> tuple[int, list[dict[str, Any]], bool]:
    """Fetch XKDR measurements and split window/stations if X-Truncated=true."""
    params: list[tuple[str, str]] = []
    for st in station_ids:
        params.append(("station", st))
    for param in parameters:
        params.append(("parameter", param))
    params.extend(
        [
            ("start", start_date.isoformat()),
            ("end", end_date.isoformat()),
            ("agg", "hourly"),
            ("format", "json"),
        ]
    )
    if limit is not None:
        params.append(("limit", str(limit)))

    status_code, rows, truncated = _fetch_xkdr_page(
        session=session,
        url=url,
        headers=headers,
        params=params,
        timeout_sec=timeout_sec,
        max_retries=max_retries,
        retry_backoff_sec=retry_backoff_sec,
        sleep_fn=sleep_fn,
    )

    if not truncated or depth >= 4:
        return status_code, rows, truncated

    # If multiple stations were batched, retry per station first.
    if len(station_ids) > 1:
        combined: list[dict[str, Any]] = []
        any_truncated = False
        for st in station_ids:
            status_code, sub_rows, sub_trunc = _fetch_with_truncation_handling(
                session=session,
                url=url,
                headers=headers,
                station_ids=[st],
                parameters=parameters,
                start_date=start_date,
                end_date=end_date,
                timeout_sec=timeout_sec,
                limit=limit,
                max_retries=max_retries,
                retry_backoff_sec=retry_backoff_sec,
                sleep_fn=sleep_fn,
                depth=depth + 1,
            )
            combined.extend(sub_rows)
            any_truncated = any_truncated or sub_trunc
        return status_code, combined, any_truncated

    # Single station over multi-day range: split date range in half.
    if start_date < end_date:
        mid = start_date + timedelta(days=(end_date - start_date).days // 2)
        left_status, left_rows, left_trunc = _fetch_with_truncation_handling(
            session=session,
            url=url,
            headers=headers,
            station_ids=station_ids,
            parameters=parameters,
            start_date=start_date,
            end_date=mid,
            timeout_sec=timeout_sec,
            limit=limit,
            max_retries=max_retries,
            retry_backoff_sec=retry_backoff_sec,
            sleep_fn=sleep_fn,
            depth=depth + 1,
        )
        right_status, right_rows, right_trunc = _fetch_with_truncation_handling(
            session=session,
            url=url,
            headers=headers,
            station_ids=station_ids,
            parameters=parameters,
            start_date=mid + timedelta(days=1),
            end_date=end_date,
            timeout_sec=timeout_sec,
            limit=limit,
            max_retries=max_retries,
            retry_backoff_sec=retry_backoff_sec,
            sleep_fn=sleep_fn,
            depth=depth + 1,
        )
        return right_status or left_status, left_rows + right_rows, (left_trunc or right_trunc)

    return status_code, rows, True


def ingest_live_aq(
    config: AppConfig,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    lookback_hours: int = 72,
    station_ids: Sequence[str] | None = None,
    limit: int | None = None,
    max_retries: int = 3,
    retry_backoff_sec: float = 1.0,
    session: requests.Session | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_ist: datetime | None = None,
) -> IngestionRunResult:
    """Execute one idempotent live AQ ingestion cycle into DuckDB."""
    if not config.xkdr_api_key:
        raise LiveAQIngestionError("XKDR_API_KEY is required for live AQ ingestion.")

    current_ist = parse_ist_timestamp(now_ist or datetime.now(tz=IST))
    if end_date is None:
        end_date = current_ist.date()
    if start_date is None:
        start_date = (current_ist - timedelta(hours=lookback_hours)).date()
    if start_date > end_date:
        raise ValueError(f"start_date ({start_date}) must be <= end_date ({end_date})")

    target_stations = tuple(
        station_ids if station_ids is not None else [s.station_id for s in config.stations]
    )
    configured_station_set = {s.station_id for s in config.stations}
    for st in target_stations:
        if st not in configured_station_set:
            raise ValueError(f"Requested unknown station_id: {st}")

    parameters = tuple(config.aq_source["parameters"])
    expected_unit = str(config.aq_source["expected_unit"])
    base_url = str(config.aq_source["base_url"]).rstrip("/")
    measurements_url = f"{base_url}/measurements"
    timeout_sec = int(config.aq_source["timeout_sec"])
    headers = {"Authorization": f"Bearer {config.xkdr_api_key}"}

    run_id = uuid.uuid4().hex
    requested_at_ist = format_ist_timestamp(current_ist)
    request_params_meta = {
        "stations": list(target_stations),
        "parameters": list(parameters),
        "start": start_date.isoformat(),
        "end": end_date.isoformat(),
        "agg": "hourly",
        "limit": limit,
    }

    db_path: Path = config.storage["live_aq_db"]
    db_path.parent.mkdir(parents=True, exist_ok=True)

    http_status: int | None = None
    raw_rows: list[dict[str, Any]] = []
    truncated = False
    error_message: str | None = None
    close_session = session is None
    active_session = session or requests.Session()

    try:
        http_status, raw_rows, truncated = _fetch_with_truncation_handling(
            session=active_session,
            url=measurements_url,
            headers=headers,
            station_ids=target_stations,
            parameters=parameters,
            start_date=start_date,
            end_date=end_date,
            timeout_sec=timeout_sec,
            limit=limit,
            max_retries=max_retries,
            retry_backoff_sec=retry_backoff_sec,
            sleep_fn=sleep_fn,
        )
    except LiveAQIngestionError as exc:
        error_message = str(exc)
    finally:
        if close_session:
            active_session.close()

    ingested_dt = parse_ist_timestamp(now_ist or datetime.now(tz=IST))
    ingested_at_ist = format_ist_timestamp(ingested_dt)

    accepted_by_key: dict[str, tuple[AQObservationRecord, int | None]] = {}
    rejections: list[tuple[str, str, str, str | None, str | None, str | None, str, str]] = []
    deduplicated_count = 0

    for row in raw_rows:
        if not isinstance(row, Mapping):
            rejections.append(
                (
                    uuid.uuid4().hex,
                    run_id,
                    ingested_at_ist,
                    None,
                    None,
                    None,
                    "invalid_row_type",
                    json.dumps({"raw": str(row)}),
                )
            )
            continue

        raw_station = row.get("station_id") or row.get("station")
        raw_param = row.get("parameter_name") or row.get("parameter")
        raw_ts = row.get("period_start") or row.get("timestamp") or row.get("collected_at")
        raw_unit = row.get("unit") if row.get("unit") is not None else expected_unit
        raw_count = row.get("count")

        rejection_reason: str | None = None
        parsed_val: float | None = None
        record: AQObservationRecord | None = None

        if raw_station not in configured_station_set:
            rejection_reason = f"unknown_station:{raw_station}"
        elif raw_ts is None:
            rejection_reason = "missing_timestamp"
        else:
            try:
                parsed_ts = parse_ist_timestamp(str(raw_ts), assume_ist=True)
            except ContractValidationError as exc:
                rejection_reason = f"invalid_timestamp:{exc}"
            else:
                try:
                    raw_val_field = _extract_value_field(row)
                    parsed_val = _parse_numeric_or_none(raw_val_field)
                except (KeyError, ValueError) as exc:
                    rejection_reason = f"invalid_value:{exc}"
                else:
                    try:
                        record = AQObservationRecord(
                            station_id=str(raw_station),
                            parameter_name=str(raw_param),
                            valid_timestamp_ist=parsed_ts,
                            value=parsed_val,
                            unit=str(raw_unit),
                            source="xkdr",
                            ingested_at_ist=ingested_dt,
                            qa_category="unscreened",
                            is_training_target_valid=False,
                            is_primary_training_eligible=False,
                        )
                    except ContractValidationError as exc:
                        rejection_reason = f"contract_validation_failed:{exc}"

        if rejection_reason is not None or record is None:
            rejections.append(
                (
                    uuid.uuid4().hex,
                    run_id,
                    ingested_at_ist,
                    str(raw_station) if raw_station is not None else None,
                    str(raw_param) if raw_param is not None else None,
                    str(raw_ts) if raw_ts is not None else None,
                    rejection_reason or "unknown_rejection",
                    json.dumps(dict(row), default=str),
                )
            )
            continue

        obs_key = build_observation_key(
            record.station_id, record.parameter_name, record.valid_timestamp_ist
        )
        if obs_key in accepted_by_key:
            deduplicated_count += 1
        sample_count = int(raw_count) if raw_count is not None else None
        accepted_by_key[obs_key] = (record, sample_count)

    observed_stations = tuple(
        sorted({rec.station_id for rec, _ in accepted_by_key.values()})
    )
    missing_stations = tuple(
        st for st in target_stations if st not in set(observed_stations)
    )
    station_coverage_complete = len(missing_stations) == 0 and error_message is None

    if error_message is not None:
        response_status = "failed"
    elif not accepted_by_key and len(raw_rows) == 0:
        response_status = "empty"
    elif not station_coverage_complete or truncated or rejections:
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
                        sample_count,
                        requested_at_ist,
                        ingested_at_ist,
                        run_id,
                    )
                    for obs_key, (rec, sample_count) in accepted_by_key.items()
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
                        run_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    obs_params,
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
                    http_status,
                    response_status,
                    station_coverage_complete,
                    json.dumps(list(target_stations)),
                    json.dumps(list(observed_stations)),
                    json.dumps(list(missing_stations)),
                    len(raw_rows),
                    len(accepted_by_key),
                    len(rejections),
                    inserted_count,
                    updated_count,
                    deduplicated_count,
                    truncated,
                    error_message,
                ],
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
    finally:
        conn.close()

    return IngestionRunResult(
        run_id=run_id,
        requested_at_ist=requested_at_ist,
        ingested_at_ist=ingested_at_ist,
        http_status=http_status,
        response_status=response_status,
        station_coverage_complete=station_coverage_complete,
        stations_expected=target_stations,
        stations_observed=observed_stations,
        missing_stations=missing_stations,
        records_received=len(raw_rows),
        records_accepted=len(accepted_by_key),
        records_rejected=len(rejections),
        records_inserted=inserted_count,
        records_updated=updated_count,
        records_deduplicated=deduplicated_count,
        truncated=truncated,
        error_message=error_message,
    )


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run one live XKDR AQ ingestion cycle into DuckDB."
    )
    parser.add_argument(
        "--lookback-hours",
        type=int,
        default=72,
        help="Lookback window in hours when --start is not specified (default: 72).",
    )
    parser.add_argument(
        "--start",
        type=str,
        default=None,
        help="Optional IST start date (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--end",
        type=str,
        default=None,
        help="Optional IST end date (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional explicit XKDR API row limit.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    cfg = load_app_config(require_secrets=True)
    logging.basicConfig(level=getattr(logging, cfg.logging["level"], logging.INFO))

    start_d = date.fromisoformat(args.start) if args.start else None
    end_d = date.fromisoformat(args.end) if args.end else None

    result = ingest_live_aq(
        cfg,
        start_date=start_d,
        end_date=end_d,
        lookback_hours=args.lookback_hours,
        limit=args.limit,
    )
    summary = {
        "run_id": result.run_id,
        "requested_at_ist": result.requested_at_ist,
        "ingested_at_ist": result.ingested_at_ist,
        "http_status": result.http_status,
        "response_status": result.response_status,
        "station_coverage_complete": result.station_coverage_complete,
        "stations_expected": list(result.stations_expected),
        "stations_observed": list(result.stations_observed),
        "missing_stations": list(result.missing_stations),
        "records_received": result.records_received,
        "records_accepted": result.records_accepted,
        "records_rejected": result.records_rejected,
        "records_inserted": result.records_inserted,
        "records_updated": result.records_updated,
        "records_deduplicated": result.records_deduplicated,
        "truncated": result.truncated,
        "error_message": result.error_message,
    }
    print(json.dumps(summary, indent=2))
    return 1 if result.response_status == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
