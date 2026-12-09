"""Incremental live feature-generation pipeline for ERR operational forecasting.

Reuses the frozen model feature definitions from:
- src/features/temporal.py (11 temporal/cyclical features)
- src/features/weather.py (7 raw + 7 derived meteorological features)
- src/features/air_quality.py semantics (14 elapsed-time AQ lag/rolling features)
- data/processed/model_features/feature_manifest.json (39 declared predictors)

Reads read-only from data/live/aq_observations.duckdb and
data/live/weather_forecasts.duckdb, and writes idempotently into isolated
data/live/live_features.duckdb without generating future training targets.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
from typing import Any, Sequence
import uuid

import duckdb

from src.config import AppConfig, load_app_config
from src.contracts import IST, format_ist_timestamp, parse_ist_timestamp
from src.features.temporal import TEMPORAL_FEATURE_COLS, temporal_select_sql
from src.features.weather import WEATHER_FEATURE_COLS, build_weather_features_cte
from src.ingestion.live_weather_ingest import CrossRunMixError, assert_single_forecast_run
from src.models.model_utils import FORBIDDEN_PREDICTOR_COLS, load_declared_feature_cols

SCHEMA_VERSION = 1
COMPONENT_NAME = "live_feature_generation"
DEFAULT_HORIZONS: tuple[int, ...] = (24, 48, 72)
EXCLUDED_AQ_QA_CATEGORIES: frozenset[str] = frozenset({"confirmed_invalid", "strongly_suspicious"})

INTEGER_FEATURE_COLS: frozenset[str] = frozenset(
    {
        "hour_ist",
        "day_of_week",
        "month",
        "season_code",
        "aq_roll_count_24h",
        "aq_roll_count_72h",
        "aq_roll_count_168h",
    }
)
BOOLEAN_FEATURE_COLS: frozenset[str] = frozenset({"is_weekend"})

logger = logging.getLogger(__name__)


class LiveFeatureGenerationError(RuntimeError):
    """Raised when live feature generation fails validation or leakage guards."""


@dataclass(frozen=True)
class LiveFeatureRunResult:
    feature_run_id: str
    forecast_origin_ist: str
    forecast_run_id: str
    generated_at_ist: str
    stations_evaluated: tuple[str, ...]
    horizons: tuple[int, ...]
    rows_generated: int
    rows_inserted: int
    rows_updated: int
    status: str
    notes: str | None = None


def init_live_features_db(
    conn: duckdb.DuckDBPyConnection,
    declared_feature_cols: Sequence[str],
) -> None:
    """Create isolated live feature tables if absent."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_metadata (
            component VARCHAR PRIMARY KEY,
            schema_version INTEGER NOT NULL,
            updated_at_ist VARCHAR NOT NULL
        );
        """
    )
    feature_col_defs = []
    for col in declared_feature_cols:
        if col in BOOLEAN_FEATURE_COLS:
            dtype = "BOOLEAN"
        elif col in INTEGER_FEATURE_COLS:
            dtype = "INTEGER"
        else:
            dtype = "DOUBLE"
        feature_col_defs.append(f"{col} {dtype}")

    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS live_model_features (
            feature_key VARCHAR PRIMARY KEY,
            feature_run_id VARCHAR NOT NULL,
            feature_schema_version INTEGER NOT NULL,
            station_id VARCHAR NOT NULL,
            parameter_name VARCHAR NOT NULL,
            horizon_hours INTEGER NOT NULL,
            forecast_origin_ist VARCHAR NOT NULL,
            valid_timestamp_ist VARCHAR NOT NULL,
            forecast_run_id VARCHAR NOT NULL,
            weather_fetched_at_ist VARCHAR NOT NULL,
            grid_id VARCHAR NOT NULL,
            grid_lat DOUBLE NOT NULL,
            grid_lon DOUBLE NOT NULL,
            weather_model VARCHAR NOT NULL,
            weather_source VARCHAR NOT NULL,
            aq_source VARCHAR,
            aq_sensor_id VARCHAR,
            aq_freshness_status VARCHAR NOT NULL,
            aq_newest_obs_ist VARCHAR,
            aq_roll_mean_168h_available BOOLEAN NOT NULL,
            aq_history_sufficient BOOLEAN NOT NULL,
            generated_at_ist VARCHAR NOT NULL,
            missing_features_json VARCHAR NOT NULL,
            missing_features_count INTEGER NOT NULL,
            {", ".join(feature_col_defs)}
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS live_feature_runs (
            feature_run_id VARCHAR PRIMARY KEY,
            forecast_origin_ist VARCHAR NOT NULL,
            forecast_run_id VARCHAR NOT NULL,
            generated_at_ist VARCHAR NOT NULL,
            stations_evaluated_json VARCHAR NOT NULL,
            horizons_json VARCHAR NOT NULL,
            rows_generated INTEGER NOT NULL,
            rows_inserted INTEGER NOT NULL,
            rows_updated INTEGER NOT NULL,
            status VARCHAR NOT NULL,
            notes VARCHAR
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


def _select_weather_run_id(
    wx_conn: duckdb.DuckDBPyConnection,
    forecast_origin_ist: datetime,
    explicit_forecast_run_id: str | None,
) -> tuple[str, datetime]:
    if explicit_forecast_run_id is not None:
        rows = wx_conn.execute(
            """
            SELECT DISTINCT forecast_run_id, fetched_at_ist
            FROM icon_grid_forecasts
            WHERE forecast_run_id = ?;
            """,
            [explicit_forecast_run_id],
        ).fetchall()
        if not rows:
            raise LiveFeatureGenerationError(
                f"Selected forecast_run_id '{explicit_forecast_run_id}' not found in weather DB."
            )
        fetched_dt = parse_ist_timestamp(rows[0][1], assume_ist=False)
        if fetched_dt > forecast_origin_ist:
            raise LiveFeatureGenerationError(
                f"Forecast run '{explicit_forecast_run_id}' fetched at {rows[0][1]} "
                f"is after forecast_origin_ist {format_ist_timestamp(forecast_origin_ist)}."
            )
        return str(rows[0][0]), fetched_dt

    origin_str = format_ist_timestamp(forecast_origin_ist)
    row = wx_conn.execute(
        """
        SELECT forecast_run_id, fetched_at_ist
        FROM weather_ingestion_runs
        WHERE response_status IN ('success', 'partial_success')
          AND fetched_at_ist <= ?
        ORDER BY fetched_at_ist DESC
        LIMIT 1;
        """,
        [origin_str],
    ).fetchone()
    if not row:
        raise LiveFeatureGenerationError(
            f"No eligible weather forecast_run_id found with fetched_at_ist <= {origin_str}."
        )
    return str(row[0]), parse_ist_timestamp(row[1], assume_ist=False)


def _load_weather_features_for_run(
    wx_conn: duckdb.DuckDBPyConnection,
    forecast_run_id: str,
    forecast_origin_ist: datetime,
) -> dict[tuple[str, str], dict[str, Any]]:
    raw_rows = wx_conn.execute(
        """
        SELECT forecast_run_id, grid_id, requested_lat, requested_lon,
               valid_timestamp_ist, model, source, fetched_at_ist,
               temperature_2m, relative_humidity_2m, wind_speed_10m,
               wind_direction_10m, precipitation, surface_pressure, cloud_cover
        FROM icon_grid_forecasts
        WHERE forecast_run_id = ?
        ORDER BY grid_id, valid_timestamp_ist;
        """,
        [forecast_run_id],
    ).fetchall()
    if not raw_rows:
        raise LiveFeatureGenerationError(
            f"No forecast grid rows found for forecast_run_id='{forecast_run_id}'."
        )

    assert_single_forecast_run([{"forecast_run_id": r[0]} for r in raw_rows])
    for r in raw_rows:
        fetched_dt = parse_ist_timestamp(r[7], assume_ist=False)
        if fetched_dt > forecast_origin_ist:
            raise LiveFeatureGenerationError(
                f"Weather row fetched at {r[7]} exceeds forecast_origin_ist "
                f"{format_ist_timestamp(forecast_origin_ist)}."
            )

    mem = duckdb.connect(":memory:")
    try:
        mem.execute(
            """
            CREATE TABLE raw_wx (
                grid_id VARCHAR,
                grid_lat DOUBLE,
                grid_lon DOUBLE,
                valid_timestamp_ist VARCHAR,
                valid_ts_naive TIMESTAMP,
                model VARCHAR,
                source VARCHAR,
                temperature_2m DOUBLE,
                relative_humidity_2m DOUBLE,
                wind_speed_10m DOUBLE,
                wind_direction_10m DOUBLE,
                precipitation DOUBLE,
                surface_pressure DOUBLE,
                cloud_cover DOUBLE
            );
            """
        )
        mem.executemany(
            """
            INSERT INTO raw_wx VALUES (
                ?, ?, ?, ?, CAST(SUBSTR(?, 1, 19) AS TIMESTAMP), ?, ?,
                ?, ?, ?, ?, ?, ?, ?
            );
            """,
            [
                (
                    r[1],
                    r[2],
                    r[3],
                    r[4],
                    r[4],
                    r[5],
                    r[6],
                    r[8],
                    r[9],
                    r[10],
                    r[11],
                    r[12],
                    r[13],
                    r[14],
                )
                for r in raw_rows
            ],
        )
        wx_cte = build_weather_features_cte("raw_wx", ts_col="valid_ts_naive", include_lead=False)
        temporal_sql = temporal_select_sql("w.weather_ts_ist")
        query = f"""
        WITH {wx_cte}
        SELECT
            w.grid_id,
            r.valid_timestamp_ist,
            w.grid_lat,
            w.grid_lon,
            w.weather_model,
            w.weather_source,
            {temporal_sql},
            {", ".join(f"w.{c}" for c in WEATHER_FEATURE_COLS)}
        FROM weather_with_dynamics w
        JOIN raw_wx r
          ON w.grid_id = r.grid_id
         AND w.weather_ts_ist = r.valid_ts_naive;
        """
        cur = mem.execute(query)
        col_names = [d[0] for d in cur.description]
        result: dict[tuple[str, str], dict[str, Any]] = {}
        for row in cur.fetchall():
            rec = dict(zip(col_names, row))
            result[(str(rec["grid_id"]), str(rec["valid_timestamp_ist"]))] = rec
        return result
    finally:
        mem.close()


def _compute_aq_features_at_origin(
    aq_conn: duckdb.DuckDBPyConnection,
    *,
    station_id: str,
    parameter_name: str,
    forecast_origin_ist: datetime,
    stale_after_hours: int,
    offline_after_hours: int,
    min_history_hours: int,
    station_disabled: bool,
) -> dict[str, Any]:
    origin_str = format_ist_timestamp(forecast_origin_ist)
    lookback_start_str = format_ist_timestamp(forecast_origin_ist - timedelta(hours=168))

    freshness_row = aq_conn.execute(
        """
        SELECT freshness_status, source_sensor_id, source
        FROM aq_sensor_freshness
        WHERE station_id = ? AND parameter_name = ?
        ORDER BY checked_at_ist DESC
        LIMIT 1;
        """,
        [station_id, parameter_name],
    ).fetchone()

    if station_disabled or (freshness_row and freshness_row[0] == "disabled"):
        return {
            "aq_source": freshness_row[2] if freshness_row else None,
            "aq_sensor_id": freshness_row[1] if freshness_row else None,
            "aq_freshness_status": "disabled",
            "aq_newest_obs_ist": None,
            "aq_history_sufficient": False,
            "features": _empty_aq_features(),
        }

    rows = aq_conn.execute(
        """
        SELECT valid_timestamp_ist, value, source, source_sensor_id
        FROM aq_observations
        WHERE station_id = ?
          AND parameter_name = ?
          AND valid_timestamp_ist <= ?
          AND valid_timestamp_ist >= ?
          AND value IS NOT NULL
          AND qa_category NOT IN ('confirmed_invalid', 'strongly_suspicious')
        ORDER BY valid_timestamp_ist ASC;
        """,
        [station_id, parameter_name, origin_str, lookback_start_str],
    ).fetchall()

    if not rows:
        status = freshness_row[0] if freshness_row else "offline"
        return {
            "aq_source": freshness_row[2] if freshness_row else None,
            "aq_sensor_id": freshness_row[1] if freshness_row else None,
            "aq_freshness_status": status,
            "aq_newest_obs_ist": None,
            "aq_history_sufficient": False,
            "features": _empty_aq_features(),
        }

    newest_obs_str = str(rows[-1][0])
    newest_obs_dt = parse_ist_timestamp(newest_obs_str, assume_ist=False)
    age_hours = (forecast_origin_ist - newest_obs_dt).total_seconds() / 3600.0
    if age_hours <= stale_after_hours:
        computed_freshness = "fresh"
    elif age_hours <= offline_after_hours:
        computed_freshness = "stale"
    else:
        computed_freshness = "offline"

    # Do not use stale/offline AQ observations as current inputs
    if computed_freshness != "fresh":
        return {
            "aq_source": str(rows[-1][2]),
            "aq_sensor_id": rows[-1][3],
            "aq_freshness_status": computed_freshness,
            "aq_newest_obs_ist": newest_obs_str,
            "aq_history_sufficient": False,
            "features": _empty_aq_features(),
        }

    mem = duckdb.connect(":memory:")
    try:
        mem.execute("CREATE TABLE obs (obs_ts TIMESTAMP, aq_value DOUBLE);")
        mem.executemany(
            "INSERT INTO obs VALUES (CAST(SUBSTR(?, 1, 19) AS TIMESTAMP), ?);",
            [(r[0], r[1]) for r in rows],
        )
        origin_naive = forecast_origin_ist.strftime("%Y-%m-%d %H:%M:%S")
        aq_row = mem.execute(
            f"""
            WITH eval_pt AS (
                SELECT TIMESTAMP '{origin_naive}' AS origin_ts
            ),
            l0 AS (SELECT aq_value FROM obs WHERE obs_ts = TIMESTAMP '{origin_naive}'),
            l1 AS (SELECT aq_value FROM obs WHERE obs_ts = TIMESTAMP '{origin_naive}' - INTERVAL '1 hours'),
            l24 AS (SELECT aq_value FROM obs WHERE obs_ts = TIMESTAMP '{origin_naive}' - INTERVAL '24 hours'),
            l48 AS (SELECT aq_value FROM obs WHERE obs_ts = TIMESTAMP '{origin_naive}' - INTERVAL '48 hours'),
            l168 AS (SELECT aq_value FROM obs WHERE obs_ts = TIMESTAMP '{origin_naive}' - INTERVAL '168 hours'),
            w24 AS (
                SELECT AVG(aq_value) AS m24, STDDEV_SAMP(aq_value) AS s24, CAST(COUNT(aq_value) AS INTEGER) AS c24
                FROM obs
                WHERE obs_ts BETWEEN TIMESTAMP '{origin_naive}' - INTERVAL '23 hours' AND TIMESTAMP '{origin_naive}'
            ),
            w72 AS (
                SELECT AVG(aq_value) AS m72, STDDEV_SAMP(aq_value) AS s72, CAST(COUNT(aq_value) AS INTEGER) AS c72
                FROM obs
                WHERE obs_ts BETWEEN TIMESTAMP '{origin_naive}' - INTERVAL '71 hours' AND TIMESTAMP '{origin_naive}'
            ),
            w168 AS (
                SELECT AVG(aq_value) AS m168, CAST(COUNT(aq_value) AS INTEGER) AS c168
                FROM obs
                WHERE obs_ts BETWEEN TIMESTAMP '{origin_naive}' - INTERVAL '167 hours' AND TIMESTAMP '{origin_naive}'
            )
            SELECT
                (SELECT aq_value FROM l0) AS aq_origin_lag_0h,
                (SELECT aq_value FROM l1) AS aq_origin_lag_1h,
                (SELECT aq_value FROM l24) AS aq_origin_lag_24h,
                (SELECT aq_value FROM l48) AS aq_origin_lag_48h,
                (SELECT aq_value FROM l168) AS aq_origin_lag_168h,
                w24.m24 AS aq_roll_mean_24h,
                w24.s24 AS aq_roll_std_24h,
                COALESCE(w24.c24, 0) AS aq_roll_count_24h,
                w72.m72 AS aq_roll_mean_72h,
                w72.s72 AS aq_roll_std_72h,
                COALESCE(w72.c72, 0) AS aq_roll_count_72h,
                w168.m168 AS aq_roll_mean_168h,
                COALESCE(w168.c168, 0) AS aq_roll_count_168h,
                (SELECT aq_value FROM l0) - (SELECT aq_value FROM l24) AS aq_origin_diff_24h
            FROM w24, w72, w168;
            """
        ).fetchone()
        cols = [
            "aq_origin_lag_0h",
            "aq_origin_lag_1h",
            "aq_origin_lag_24h",
            "aq_origin_lag_48h",
            "aq_origin_lag_168h",
            "aq_roll_mean_24h",
            "aq_roll_std_24h",
            "aq_roll_count_24h",
            "aq_roll_mean_72h",
            "aq_roll_std_72h",
            "aq_roll_count_72h",
            "aq_roll_mean_168h",
            "aq_roll_count_168h",
            "aq_origin_diff_24h",
        ]
        feat_dict = dict(zip(cols, aq_row))
        history_sufficient = int(feat_dict["aq_roll_count_168h"]) >= min_history_hours
        return {
            "aq_source": str(rows[-1][2]),
            "aq_sensor_id": rows[-1][3],
            "aq_freshness_status": "fresh",
            "aq_newest_obs_ist": newest_obs_str,
            "aq_history_sufficient": history_sufficient,
            "features": feat_dict,
        }
    finally:
        mem.close()


def _empty_aq_features() -> dict[str, Any]:
    return {
        "aq_origin_lag_0h": None,
        "aq_origin_lag_1h": None,
        "aq_origin_lag_24h": None,
        "aq_origin_lag_48h": None,
        "aq_origin_lag_168h": None,
        "aq_roll_mean_24h": None,
        "aq_roll_std_24h": None,
        "aq_roll_count_24h": 0,
        "aq_roll_mean_72h": None,
        "aq_roll_std_72h": None,
        "aq_roll_count_72h": 0,
        "aq_roll_mean_168h": None,
        "aq_roll_count_168h": 0,
        "aq_origin_diff_24h": None,
    }


def generate_live_features(
    config: AppConfig,
    *,
    forecast_origin_ist: datetime | None = None,
    forecast_run_id: str | None = None,
    horizons: Sequence[int] = DEFAULT_HORIZONS,
    feature_manifest_path: Path = Path("data/processed/model_features/feature_manifest.json"),
    now_ist: datetime | None = None,
) -> LiveFeatureRunResult:
    """Generate model-ready live feature rows for all stations, pollutants, and horizons."""
    declared_feature_cols = load_declared_feature_cols(feature_manifest_path)
    overlap = FORBIDDEN_PREDICTOR_COLS.intersection(declared_feature_cols)
    if overlap:
        raise LiveFeatureGenerationError(f"Leakage columns in manifest: {sorted(overlap)}")

    origin_dt = parse_ist_timestamp(forecast_origin_ist or now_ist or datetime.now(tz=IST))
    # Snap origin to top of hour for hourly target alignment if caller didn't pass exact hour
    if forecast_origin_ist is None:
        origin_dt = origin_dt.replace(minute=0, second=0, microsecond=0)
    origin_str = format_ist_timestamp(origin_dt)
    generated_at_str = format_ist_timestamp(parse_ist_timestamp(now_ist or datetime.now(tz=IST)))
    feature_run_id = uuid.uuid4().hex

    aq_db_path = config.storage["live_aq_db"]
    wx_db_path = config.storage["live_weather_db"]
    out_db_path = config.storage["live_features_db"]
    if not aq_db_path.exists():
        raise LiveFeatureGenerationError(f"Missing live AQ DuckDB: {aq_db_path}")
    if not wx_db_path.exists():
        raise LiveFeatureGenerationError(f"Missing live weather DuckDB: {wx_db_path}")

    stale_h = int(config.freshness_thresholds["aq_stale_after_hours"])
    offline_h = int(config.freshness_thresholds["aq_offline_after_hours"])
    min_hist_h = int(config.freshness_thresholds["min_station_history_hours"])
    parameters = tuple(config.aq_source["parameters"])
    resolved_horizons = tuple(int(h) for h in horizons)

    wx_conn = duckdb.connect(str(wx_db_path), read_only=True)
    aq_conn = duckdb.connect(str(aq_db_path), read_only=True)
    try:
        selected_wx_run_id, wx_fetched_dt = _select_weather_run_id(
            wx_conn, origin_dt, forecast_run_id
        )
        wx_fetched_str = format_ist_timestamp(wx_fetched_dt)
        wx_features_map = _load_weather_features_for_run(
            wx_conn, selected_wx_run_id, origin_dt
        )

        rows_to_persist: list[tuple[Any, ...]] = []
        for st in config.stations:
            st_disabled = st.openaq is not None and not st.openaq.enabled
            for param in parameters:
                aq_info = _compute_aq_features_at_origin(
                    aq_conn,
                    station_id=st.station_id,
                    parameter_name=param,
                    forecast_origin_ist=origin_dt,
                    stale_after_hours=stale_h,
                    offline_after_hours=offline_h,
                    min_history_hours=min_hist_h,
                    station_disabled=st_disabled,
                )
                aq_feats = aq_info["features"]
                roll_168_avail = aq_feats["aq_roll_mean_168h"] is not None

                for h in resolved_horizons:
                    valid_dt = origin_dt + timedelta(hours=h)
                    valid_str = format_ist_timestamp(valid_dt)
                    wx_rec = wx_features_map.get((st.icon_grid_id, valid_str))

                    combined_feats: dict[str, Any] = {}
                    combined_feats.update(aq_feats)
                    if wx_rec is not None:
                        for col in TEMPORAL_FEATURE_COLS + WEATHER_FEATURE_COLS:
                            combined_feats[col] = wx_rec.get(col)
                        wx_model = str(wx_rec["weather_model"])
                        wx_source = str(wx_rec["weather_source"])
                    else:
                        # Compute temporal features deterministically even if weather horizon is absent
                        mem_t = duckdb.connect(":memory:")
                        try:
                            t_sql = temporal_select_sql("ts")
                            t_row = mem_t.execute(
                                f"SELECT {t_sql} FROM (SELECT TIMESTAMP '{valid_dt.strftime('%Y-%m-%d %H:%M:%S')}' AS ts);"
                            ).fetchone()
                            for t_col, t_val in zip(TEMPORAL_FEATURE_COLS, t_row):
                                combined_feats[t_col] = t_val
                        finally:
                            mem_t.close()
                        for w_col in WEATHER_FEATURE_COLS:
                            combined_feats[w_col] = None
                        wx_model = str(config.weather_source.get("model", "icon_global"))
                        wx_source = str(config.weather_source.get("provider", "open-meteo-forecast-live"))

                    missing_cols = [
                        c for c in declared_feature_cols if combined_feats.get(c) is None
                    ]
                    fkey = f"{origin_str}|{st.station_id}|{param}|{h}|{selected_wx_run_id}"
                    ordered_feat_vals = [combined_feats.get(c) for c in declared_feature_cols]
                    rows_to_persist.append(
                        (
                            fkey,
                            feature_run_id,
                            SCHEMA_VERSION,
                            st.station_id,
                            param,
                            h,
                            origin_str,
                            valid_str,
                            selected_wx_run_id,
                            wx_fetched_str,
                            st.icon_grid_id,
                            st.icon_grid_lat,
                            st.icon_grid_lon,
                            wx_model,
                            wx_source,
                            aq_info["aq_source"],
                            aq_info["aq_sensor_id"],
                            aq_info["aq_freshness_status"],
                            aq_info["aq_newest_obs_ist"],
                            roll_168_avail,
                            aq_info["aq_history_sufficient"],
                            generated_at_str,
                            json.dumps(missing_cols),
                            len(missing_cols),
                            *ordered_feat_vals,
                        )
                    )
    finally:
        wx_conn.close()
        aq_conn.close()

    out_db_path.parent.mkdir(parents=True, exist_ok=True)
    out_conn = duckdb.connect(str(out_db_path))
    rows_inserted = 0
    rows_updated = 0
    try:
        init_live_features_db(out_conn, declared_feature_cols)
        out_conn.execute("BEGIN TRANSACTION;")
        try:
            keys = [r[0] for r in rows_to_persist]
            if keys:
                placeholders = ", ".join(["?"] * len(keys))
                existing = out_conn.execute(
                    f"SELECT feature_key FROM live_model_features WHERE feature_key IN ({placeholders});",
                    keys,
                ).fetchall()
                existing_keys = {r[0] for r in existing}
                rows_updated = len(existing_keys)
                rows_inserted = len(keys) - rows_updated

                col_placeholders = ", ".join(["?"] * (24 + len(declared_feature_cols)))
                out_conn.executemany(
                    f"""
                    INSERT OR REPLACE INTO live_model_features VALUES ({col_placeholders});
                    """,
                    rows_to_persist,
                )

            out_conn.execute(
                """
                INSERT INTO live_feature_runs (
                    feature_run_id, forecast_origin_ist, forecast_run_id,
                    generated_at_ist, stations_evaluated_json, horizons_json,
                    rows_generated, rows_inserted, rows_updated, status, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                [
                    feature_run_id,
                    origin_str,
                    selected_wx_run_id,
                    generated_at_str,
                    json.dumps([s.station_id for s in config.stations]),
                    json.dumps(list(resolved_horizons)),
                    len(rows_to_persist),
                    rows_inserted,
                    rows_updated,
                    "success",
                    None,
                ],
            )
            out_conn.execute("COMMIT;")
        except Exception:
            out_conn.execute("ROLLBACK;")
            raise
    finally:
        out_conn.close()

    return LiveFeatureRunResult(
        feature_run_id=feature_run_id,
        forecast_origin_ist=origin_str,
        forecast_run_id=selected_wx_run_id,
        generated_at_ist=generated_at_str,
        stations_evaluated=tuple(s.station_id for s in config.stations),
        horizons=resolved_horizons,
        rows_generated=len(rows_to_persist),
        rows_inserted=rows_inserted,
        rows_updated=rows_updated,
        status="success",
        notes=None,
    )


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate incremental model-ready features from live AQ and ICON DuckDBs."
    )
    parser.add_argument("--forecast-origin-ist", type=str, default=None)
    parser.add_argument("--forecast-run-id", type=str, default=None)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    cfg = load_app_config(require_secrets=False, require_openaq_secret=False)
    logging.basicConfig(level=getattr(logging, cfg.logging["level"], logging.INFO))
    origin_dt = (
        parse_ist_timestamp(args.forecast_origin_ist, assume_ist=False)
        if args.forecast_origin_ist
        else None
    )
    res = generate_live_features(
        cfg,
        forecast_origin_ist=origin_dt,
        forecast_run_id=args.forecast_run_id,
    )
    print(
        json.dumps(
            {
                "feature_run_id": res.feature_run_id,
                "forecast_origin_ist": res.forecast_origin_ist,
                "forecast_run_id": res.forecast_run_id,
                "generated_at_ist": res.generated_at_ist,
                "stations_evaluated": list(res.stations_evaluated),
                "horizons": list(res.horizons),
                "rows_generated": res.rows_generated,
                "rows_inserted": res.rows_inserted,
                "rows_updated": res.rows_updated,
                "status": res.status,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
