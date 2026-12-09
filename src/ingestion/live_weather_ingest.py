"""Operational live ICON Global weather forecast ingestion from Open-Meteo.

Implements Phase 3 of the ERR production roadmap:
- Deduplicates stations onto unique icon_global grid cells before fetching.
- Preserves forecast_run_id, fetched_at_ist, and explicit issue_time_ist=NULL
  (never fabricates initialization timestamps not exposed by Open-Meteo).
- Validates units, IST (+05:30) timestamps, array completeness, and physical bounds.
- Preserves missing values as NULL and isolates live forecasts in
  data/live/weather_forecasts.duckdb without touching historical ERA5/ICON data.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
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
    ContractValidationError,
    IST,
    WEATHER_VARIABLE_NAMES,
    format_ist_timestamp,
    parse_ist_timestamp,
)
from src.ingestion.live_aq_ingest import RETRYABLE_STATUS_CODES

SCHEMA_VERSION = 1
COMPONENT_NAME = "live_weather_ingestion"
NON_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({400, 401, 403, 404, 422})

EXPECTED_HOURLY_UNITS: dict[str, str] = {
    "temperature_2m": "°C",
    "relative_humidity_2m": "%",
    "wind_speed_10m": "km/h",
    "wind_direction_10m": "°",
    "precipitation": "mm",
    "surface_pressure": "hPa",
    "cloud_cover": "%",
}

PHYSICAL_BOUNDS: dict[str, tuple[float, float]] = {
    "temperature_2m": (0.0, 50.0),
    "relative_humidity_2m": (0.0, 100.0),
    "wind_speed_10m": (0.0, 200.0),
    "wind_direction_10m": (0.0, 360.0),
    "precipitation": (0.0, 500.0),
    "surface_pressure": (900.0, 1060.0),
    "cloud_cover": (0.0, 100.0),
}

logger = logging.getLogger(__name__)


class LiveWeatherIngestionError(RuntimeError):
    """Raised on unrecoverable Open-Meteo API or payload errors."""


class CrossRunMixError(ValueError):
    """Raised when attempting to mix weather rows from different forecast_run_ids."""


@dataclass(frozen=True)
class UniqueGridSpec:
    grid_id: str
    lat: float
    lon: float
    station_ids: tuple[str, ...]


@dataclass(frozen=True)
class GridIngestionSummary:
    grid_id: str
    station_ids: tuple[str, ...]
    availability_status: str
    hours_count: int
    latest_valid_timestamp_ist: str | None
    horizon_hours_covered: float | None
    missing_variables: tuple[str, ...]
    oob_count: int
    error_message: str | None = None


@dataclass(frozen=True)
class LiveWeatherRunResult:
    run_id: str
    forecast_run_id: str
    requested_at_ist: str
    fetched_at_ist: str
    response_status: str
    grids_expected: tuple[str, ...]
    grids_succeeded: tuple[str, ...]
    missing_grids: tuple[str, ...]
    rows_inserted: int
    rows_updated: int
    missing_variables_count: int
    incomplete: bool
    grid_summaries: tuple[GridIngestionSummary, ...]
    error_message: str | None


def extract_unique_icon_grids(config: AppConfig) -> tuple[UniqueGridSpec, ...]:
    """Deduplicate configured stations onto unique icon_global grid cells."""
    grouped: dict[str, dict[str, Any]] = {}
    for st in config.stations:
        entry = grouped.setdefault(
            st.icon_grid_id,
            {"lat": st.icon_grid_lat, "lon": st.icon_grid_lon, "stations": []},
        )
        entry["stations"].append(st.station_id)
    return tuple(
        UniqueGridSpec(
            grid_id=gid,
            lat=float(info["lat"]),
            lon=float(info["lon"]),
            station_ids=tuple(sorted(info["stations"])),
        )
        for gid, info in sorted(grouped.items())
    )


def init_live_weather_db(conn: duckdb.DuckDBPyConnection) -> None:
    """Create operational weather DuckDB tables if absent."""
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
        CREATE TABLE IF NOT EXISTS weather_grid_mappings (
            station_id VARCHAR PRIMARY KEY,
            grid_id VARCHAR NOT NULL,
            grid_lat DOUBLE NOT NULL,
            grid_lon DOUBLE NOT NULL,
            model VARCHAR NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS icon_grid_forecasts (
            forecast_key VARCHAR PRIMARY KEY,
            forecast_run_id VARCHAR NOT NULL,
            grid_id VARCHAR NOT NULL,
            requested_lat DOUBLE NOT NULL,
            requested_lon DOUBLE NOT NULL,
            snapped_lat DOUBLE,
            snapped_lon DOUBLE,
            valid_timestamp_ist VARCHAR NOT NULL,
            hours_from_fetch DOUBLE NOT NULL,
            model VARCHAR NOT NULL,
            source VARCHAR NOT NULL,
            fetched_at_ist VARCHAR NOT NULL,
            issue_time_ist VARCHAR,
            temperature_2m DOUBLE,
            relative_humidity_2m DOUBLE,
            wind_speed_10m DOUBLE,
            wind_direction_10m DOUBLE,
            precipitation DOUBLE,
            surface_pressure DOUBLE,
            cloud_cover DOUBLE,
            missing_variables_json VARCHAR NOT NULL,
            oob_variables_json VARCHAR NOT NULL,
            run_id VARCHAR NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS weather_grid_availability (
            grid_id VARCHAR PRIMARY KEY,
            model VARCHAR NOT NULL,
            latest_run_id VARCHAR NOT NULL,
            latest_forecast_run_id VARCHAR NOT NULL,
            latest_fetched_at_ist VARCHAR NOT NULL,
            latest_valid_timestamp_ist VARCHAR,
            horizon_hours_covered DOUBLE,
            hours_count INTEGER NOT NULL,
            missing_variables_json VARCHAR NOT NULL,
            availability_status VARCHAR NOT NULL,
            notes VARCHAR
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS weather_ingestion_runs (
            run_id VARCHAR PRIMARY KEY,
            forecast_run_id VARCHAR NOT NULL,
            requested_at_ist VARCHAR NOT NULL,
            fetched_at_ist VARCHAR NOT NULL,
            request_params_json VARCHAR NOT NULL,
            http_status INTEGER,
            response_status VARCHAR NOT NULL,
            grids_expected_json VARCHAR NOT NULL,
            grids_succeeded_json VARCHAR NOT NULL,
            missing_grids_json VARCHAR NOT NULL,
            hours_expected INTEGER NOT NULL,
            rows_inserted INTEGER NOT NULL,
            rows_updated INTEGER NOT NULL,
            missing_variables_count INTEGER NOT NULL,
            incomplete BOOLEAN NOT NULL,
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


def _fetch_open_meteo_grid(
    *,
    session: requests.Session,
    base_url: str,
    grid: UniqueGridSpec,
    model: str,
    forecast_days: int,
    variables: Sequence[str],
    timeout_sec: int,
    max_retries: int,
    retry_backoff_sec: float,
    sleep_fn: Callable[[float], None],
) -> tuple[int, dict[str, Any]]:
    params = {
        "latitude": grid.lat,
        "longitude": grid.lon,
        "hourly": ",".join(variables),
        "models": model,
        "timezone": "Asia/Kolkata",
        "forecast_days": forecast_days,
    }
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            resp = session.get(base_url, params=params, timeout=timeout_sec)
            status_code = resp.status_code
            if status_code in RETRYABLE_STATUS_CODES and attempt < max_retries:
                retry_after = resp.headers.get("Retry-After")
                delay = (
                    float(retry_after)
                    if retry_after and retry_after.replace(".", "", 1).isdigit()
                    else retry_backoff_sec * (2**attempt)
                )
                sleep_fn(delay)
                continue
            if status_code in NON_RETRYABLE_STATUS_CODES or status_code >= 400:
                body_preview = (resp.text or "")[:300]
                raise LiveWeatherIngestionError(
                    f"Open-Meteo HTTP {status_code} for {grid.grid_id}: {body_preview}"
                )
            payload = resp.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("hourly"), dict):
                raise LiveWeatherIngestionError(
                    f"Unexpected Open-Meteo payload for {grid.grid_id}: missing 'hourly' object."
                )
            return status_code, payload
        except requests.exceptions.RequestException as exc:
            last_exc = exc
            if attempt < max_retries:
                sleep_fn(retry_backoff_sec * (2**attempt))
                continue
            raise LiveWeatherIngestionError(
                f"Open-Meteo request failed for {grid.grid_id}: {exc}"
            ) from exc
        except ValueError as exc:
            raise LiveWeatherIngestionError(
                f"Invalid JSON from Open-Meteo for {grid.grid_id}: {exc}"
            ) from exc

    raise LiveWeatherIngestionError(f"Open-Meteo exhausted retries for {grid.grid_id}: {last_exc}")


def _parse_optional_weather_float(raw_val: Any, var_name: str) -> float | None:
    if raw_val is None:
        return None
    if isinstance(raw_val, bool):
        raise LiveWeatherIngestionError(f"Boolean value in {var_name}: {raw_val!r}")
    val = float(raw_val)
    if math.isnan(val) or math.isinf(val):
        return None
    return val


def query_single_run_grid_series(
    conn: duckdb.DuckDBPyConnection,
    *,
    grid_id: str,
    forecast_run_id: str,
) -> list[dict[str, Any]]:
    """Retrieve hourly forecast rows strictly within a single forecast_run_id."""
    rows = conn.execute(
        """
        SELECT forecast_run_id, grid_id, valid_timestamp_ist, hours_from_fetch,
               fetched_at_ist, issue_time_ist,
               temperature_2m, relative_humidity_2m, wind_speed_10m,
               wind_direction_10m, precipitation, surface_pressure, cloud_cover,
               missing_variables_json
        FROM icon_grid_forecasts
        WHERE grid_id = ? AND forecast_run_id = ?
        ORDER BY valid_timestamp_ist ASC;
        """,
        [grid_id, forecast_run_id],
    ).fetchall()
    run_ids = {r[0] for r in rows}
    if len(run_ids) > 1:
        raise CrossRunMixError(f"Mixed forecast_run_ids returned: {sorted(run_ids)}")
    return [
        {
            "forecast_run_id": r[0],
            "grid_id": r[1],
            "valid_timestamp_ist": r[2],
            "hours_from_fetch": r[3],
            "fetched_at_ist": r[4],
            "issue_time_ist": r[5],
            "temperature_2m": r[6],
            "relative_humidity_2m": r[7],
            "wind_speed_10m": r[8],
            "wind_direction_10m": r[9],
            "precipitation": r[10],
            "surface_pressure": r[11],
            "cloud_cover": r[12],
            "missing_variables": json.loads(r[13]),
        }
        for r in rows
    ]


def assert_single_forecast_run(rows: Sequence[Mapping[str, Any]]) -> str:
    """Guardrail ensuring derived weather features never mix different forecast runs."""
    run_ids = {str(r["forecast_run_id"]) for r in rows if r.get("forecast_run_id") is not None}
    if len(run_ids) > 1:
        raise CrossRunMixError(
            f"Refusing to mix weather observations across forecast runs: {sorted(run_ids)}"
        )
    if not run_ids:
        raise CrossRunMixError("No forecast_run_id present in weather rows.")
    return next(iter(run_ids))


def ingest_live_weather(
    config: AppConfig,
    *,
    forecast_run_id: str | None = None,
    max_retries: int = 3,
    retry_backoff_sec: float = 1.0,
    session: requests.Session | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_ist: datetime | None = None,
) -> LiveWeatherRunResult:
    """Execute one idempotent operational icon_global weather forecast ingestion cycle."""
    ws = config.weather_source
    base_url = str(ws["base_url"])
    model = str(ws.get("model", "icon_global"))
    source = str(ws.get("provider", "open-meteo-forecast-live"))
    timeout_sec = int(ws.get("timeout_sec", 45))
    forecast_days = int(ws.get("forecast_days", 4))
    variables = tuple(ws["variables"])
    hours_expected = forecast_days * 24

    current_ist = parse_ist_timestamp(now_ist or datetime.now(tz=IST))
    requested_at_ist = format_ist_timestamp(current_ist)
    run_id = uuid.uuid4().hex
    resolved_forecast_run_id = (
        forecast_run_id
        or f"{model}_{current_ist.strftime('%Y%m%dT%H%M%S')}_ist"
    )

    grids = extract_unique_icon_grids(config)
    db_path: Path = config.storage["live_weather_db"]
    db_path.parent.mkdir(parents=True, exist_ok=True)

    grid_summaries: list[GridIngestionSummary] = []
    grids_succeeded: list[str] = []
    missing_grids: list[str] = []
    grid_errors: list[str] = []
    availability_rows: list[tuple[Any, ...]] = []
    records_by_key: dict[str, tuple[Any, ...]] = {}
    total_missing_var_cells = 0
    any_incomplete = False

    close_session = session is None
    active_session = session or requests.Session()
    fetched_dt = parse_ist_timestamp(now_ist or datetime.now(tz=IST))
    fetched_at_ist = format_ist_timestamp(fetched_dt)

    try:
        for grid in grids:
            try:
                _status, payload = _fetch_open_meteo_grid(
                    session=active_session,
                    base_url=base_url,
                    grid=grid,
                    model=model,
                    forecast_days=forecast_days,
                    variables=variables,
                    timeout_sec=timeout_sec,
                    max_retries=max_retries,
                    retry_backoff_sec=retry_backoff_sec,
                    sleep_fn=sleep_fn,
                )
                if payload.get("timezone") != "Asia/Kolkata" or payload.get("utc_offset_seconds") != 19800:
                    raise LiveWeatherIngestionError(
                        f"Unexpected timezone metadata for {grid.grid_id}: "
                        f"tz={payload.get('timezone')}, offset={payload.get('utc_offset_seconds')}"
                    )

                hourly_units = payload.get("hourly_units") or {}
                for var in variables:
                    expected_u = EXPECTED_HOURLY_UNITS.get(var)
                    actual_u = hourly_units.get(var)
                    if expected_u and actual_u and actual_u != expected_u:
                        raise LiveWeatherIngestionError(
                            f"Unexpected unit for {var} on {grid.grid_id}: {actual_u!r} != {expected_u!r}"
                        )

                hourly = payload["hourly"]
                times = hourly.get("time")
                if not isinstance(times, list) or not times:
                    raise LiveWeatherIngestionError(f"Empty hourly.time array for {grid.grid_id}")

                snapped_lat = float(payload["latitude"]) if payload.get("latitude") is not None else None
                snapped_lon = float(payload["longitude"]) if payload.get("longitude") is not None else None

                missing_arrays = [
                    var
                    for var in variables
                    if not isinstance(hourly.get(var), list) or len(hourly.get(var)) != len(times)
                ]
                if missing_arrays or len(times) < hours_expected:
                    any_incomplete = True

                grid_missing_vars_seen: set[str] = set(missing_arrays)
                grid_oob_count = 0
                latest_valid_dt: datetime | None = None
                grid_valid_count = 0

                for idx, raw_t in enumerate(times):
                    try:
                        valid_dt = parse_ist_timestamp(str(raw_t), assume_ist=True)
                    except ContractValidationError as exc:
                        raise LiveWeatherIngestionError(
                            f"Invalid timestamp {raw_t!r} for {grid.grid_id}: {exc}"
                        ) from exc

                    if latest_valid_dt is None or valid_dt > latest_valid_dt:
                        latest_valid_dt = valid_dt

                    hours_from_fetch = round((valid_dt - fetched_dt).total_seconds() / 3600.0, 2)
                    row_missing: list[str] = []
                    row_oob: list[str] = []
                    parsed_vars: dict[str, float | None] = {}

                    for var in WEATHER_VARIABLE_NAMES:
                        arr = hourly.get(var)
                        if not isinstance(arr, list) or len(arr) != len(times):
                            parsed_vars[var] = None
                            row_missing.append(var)
                            grid_missing_vars_seen.add(var)
                            total_missing_var_cells += 1
                            continue
                        val = _parse_optional_weather_float(arr[idx], var)
                        parsed_vars[var] = val
                        if val is None:
                            row_missing.append(var)
                            grid_missing_vars_seen.add(var)
                            total_missing_var_cells += 1
                        else:
                            lo, hi = PHYSICAL_BOUNDS[var]
                            if val < lo or val > hi:
                                row_oob.append(var)
                                grid_oob_count += 1

                    fkey = f"{resolved_forecast_run_id}|{grid.grid_id}|{format_ist_timestamp(valid_dt)}"
                    records_by_key[fkey] = (
                        fkey,
                        resolved_forecast_run_id,
                        grid.grid_id,
                        grid.lat,
                        grid.lon,
                        snapped_lat,
                        snapped_lon,
                        format_ist_timestamp(valid_dt),
                        hours_from_fetch,
                        model,
                        source,
                        fetched_at_ist,
                        None,  # issue_time_ist unavailable from Open-Meteo /v1/forecast
                        parsed_vars["temperature_2m"],
                        parsed_vars["relative_humidity_2m"],
                        parsed_vars["wind_speed_10m"],
                        parsed_vars["wind_direction_10m"],
                        parsed_vars["precipitation"],
                        parsed_vars["surface_pressure"],
                        parsed_vars["cloud_cover"],
                        json.dumps(row_missing),
                        json.dumps(row_oob),
                        run_id,
                    )
                    grid_valid_count += 1

                horizon_covered = (
                    round((latest_valid_dt - fetched_dt).total_seconds() / 3600.0, 2)
                    if latest_valid_dt is not None
                    else None
                )
                latest_valid_str = format_ist_timestamp(latest_valid_dt) if latest_valid_dt else None
                grid_incomplete = bool(missing_arrays) or grid_valid_count < hours_expected or bool(grid_missing_vars_seen)
                if grid_incomplete:
                    any_incomplete = True
                avail_status = "partial" if grid_incomplete else "available"

                grids_succeeded.append(grid.grid_id)
                grid_summaries.append(
                    GridIngestionSummary(
                        grid_id=grid.grid_id,
                        station_ids=grid.station_ids,
                        availability_status=avail_status,
                        hours_count=grid_valid_count,
                        latest_valid_timestamp_ist=latest_valid_str,
                        horizon_hours_covered=horizon_covered,
                        missing_variables=tuple(sorted(grid_missing_vars_seen)),
                        oob_count=grid_oob_count,
                        error_message=None,
                    )
                )
                availability_rows.append(
                    (
                        grid.grid_id,
                        model,
                        run_id,
                        resolved_forecast_run_id,
                        fetched_at_ist,
                        latest_valid_str,
                        horizon_covered,
                        grid_valid_count,
                        json.dumps(sorted(grid_missing_vars_seen)),
                        avail_status,
                        None,
                    )
                )
            except LiveWeatherIngestionError as exc:
                err_msg = str(exc)
                any_incomplete = True
                missing_grids.append(grid.grid_id)
                grid_errors.append(err_msg)
                grid_summaries.append(
                    GridIngestionSummary(
                        grid_id=grid.grid_id,
                        station_ids=grid.station_ids,
                        availability_status="failed",
                        hours_count=0,
                        latest_valid_timestamp_ist=None,
                        horizon_hours_covered=None,
                        missing_variables=(),
                        oob_count=0,
                        error_message=err_msg[:300],
                    )
                )
                availability_rows.append(
                    (
                        grid.grid_id,
                        model,
                        run_id,
                        resolved_forecast_run_id,
                        fetched_at_ist,
                        None,
                        None,
                        0,
                        json.dumps([]),
                        "failed",
                        err_msg[:300],
                    )
                )
    finally:
        if close_session:
            active_session.close()

    error_message = "; ".join(grid_errors) if grid_errors else None
    if not grids_succeeded:
        response_status = "failed"
    elif missing_grids or any_incomplete:
        response_status = "partial_success"
    else:
        response_status = "success"

    rows_inserted = 0
    rows_updated = 0

    conn = duckdb.connect(str(db_path))
    try:
        init_live_weather_db(conn)
        conn.execute("BEGIN TRANSACTION;")
        try:
            mapping_params = [
                (st.station_id, st.icon_grid_id, st.icon_grid_lat, st.icon_grid_lon, model)
                for st in config.stations
            ]
            conn.executemany(
                """
                INSERT OR REPLACE INTO weather_grid_mappings (
                    station_id, grid_id, grid_lat, grid_lon, model
                ) VALUES (?, ?, ?, ?, ?);
                """,
                mapping_params,
            )

            if records_by_key:
                keys = list(records_by_key.keys())
                placeholders = ", ".join(["?"] * len(keys))
                existing_rows = conn.execute(
                    f"SELECT forecast_key FROM icon_grid_forecasts WHERE forecast_key IN ({placeholders});",
                    keys,
                ).fetchall()
                existing_keys = {r[0] for r in existing_rows}
                rows_updated = len(existing_keys)
                rows_inserted = len(keys) - rows_updated

                conn.executemany(
                    """
                    INSERT OR REPLACE INTO icon_grid_forecasts (
                        forecast_key, forecast_run_id, grid_id,
                        requested_lat, requested_lon, snapped_lat, snapped_lon,
                        valid_timestamp_ist, hours_from_fetch, model, source,
                        fetched_at_ist, issue_time_ist,
                        temperature_2m, relative_humidity_2m, wind_speed_10m,
                        wind_direction_10m, precipitation, surface_pressure, cloud_cover,
                        missing_variables_json, oob_variables_json, run_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    list(records_by_key.values()),
                )

            if availability_rows:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO weather_grid_availability (
                        grid_id, model, latest_run_id, latest_forecast_run_id,
                        latest_fetched_at_ist, latest_valid_timestamp_ist,
                        horizon_hours_covered, hours_count, missing_variables_json,
                        availability_status, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    availability_rows,
                )

            conn.execute(
                """
                INSERT INTO weather_ingestion_runs (
                    run_id, forecast_run_id, requested_at_ist, fetched_at_ist,
                    request_params_json, http_status, response_status,
                    grids_expected_json, grids_succeeded_json, missing_grids_json,
                    hours_expected, rows_inserted, rows_updated,
                    missing_variables_count, incomplete, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                [
                    run_id,
                    resolved_forecast_run_id,
                    requested_at_ist,
                    fetched_at_ist,
                    json.dumps(
                        {
                            "model": model,
                            "source": source,
                            "forecast_days": forecast_days,
                            "variables": list(variables),
                        }
                    ),
                    None if grid_errors and not grids_succeeded else 200,
                    response_status,
                    json.dumps([g.grid_id for g in grids]),
                    json.dumps(grids_succeeded),
                    json.dumps(missing_grids),
                    hours_expected,
                    rows_inserted,
                    rows_updated,
                    total_missing_var_cells,
                    any_incomplete,
                    error_message,
                ],
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
    finally:
        conn.close()

    return LiveWeatherRunResult(
        run_id=run_id,
        forecast_run_id=resolved_forecast_run_id,
        requested_at_ist=requested_at_ist,
        fetched_at_ist=fetched_at_ist,
        response_status=response_status,
        grids_expected=tuple(g.grid_id for g in grids),
        grids_succeeded=tuple(grids_succeeded),
        missing_grids=tuple(missing_grids),
        rows_inserted=rows_inserted,
        rows_updated=rows_updated,
        missing_variables_count=total_missing_var_cells,
        incomplete=any_incomplete,
        grid_summaries=tuple(grid_summaries),
        error_message=error_message,
    )


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run one live Open-Meteo icon_global weather ingestion cycle."
    )
    parser.add_argument("--forecast-run-id", type=str, default=None)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    cfg = load_app_config(require_secrets=False, require_openaq_secret=False)
    logging.basicConfig(level=getattr(logging, cfg.logging["level"], logging.INFO))
    res = ingest_live_weather(cfg, forecast_run_id=args.forecast_run_id)
    print(
        json.dumps(
            {
                "run_id": res.run_id,
                "forecast_run_id": res.forecast_run_id,
                "requested_at_ist": res.requested_at_ist,
                "fetched_at_ist": res.fetched_at_ist,
                "response_status": res.response_status,
                "grids_expected": list(res.grids_expected),
                "grids_succeeded": list(res.grids_succeeded),
                "missing_grids": list(res.missing_grids),
                "rows_inserted": res.rows_inserted,
                "rows_updated": res.rows_updated,
                "missing_variables_count": res.missing_variables_count,
                "incomplete": res.incomplete,
                "grids": [
                    {
                        "grid_id": g.grid_id,
                        "station_ids": list(g.station_ids),
                        "availability_status": g.availability_status,
                        "hours_count": g.hours_count,
                        "latest_valid_timestamp_ist": g.latest_valid_timestamp_ist,
                        "horizon_hours_covered": g.horizon_hours_covered,
                        "missing_variables": list(g.missing_variables),
                        "oob_count": g.oob_count,
                    }
                    for g in res.grid_summaries
                ],
                "error_message": res.error_message,
            },
            indent=2,
        )
    )
    return 1 if res.response_status == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
