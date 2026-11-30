from __future__ import annotations

import duckdb

BASELINE_NAMES: tuple[str, ...] = (
    "origin_persistence",
    "rolling_mean_24h",
    "rolling_mean_168h",
    "seasonal_diurnal_climatology",
)


def fit_climatology(
    con: duckdb.DuckDBPyConnection,
    train_source: str,
    table_name: str = "climatology_lookup",
    source_is_parquet: bool = True,
) -> int:
    """Fit seasonal/diurnal climatology using eligible training targets only.

    Groups strictly by (station_id, parameter_name, season_code, hour_ist)
    without falling back across groups.
    """
    from_clause = f"read_parquet('{train_source}')" if source_is_parquet else train_source
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE {table_name} AS
        SELECT
            station_id,
            parameter_name,
            season_code,
            hour_ist,
            AVG(aq_value) AS climatology_pred,
            COUNT(*) AS train_eligible_count
        FROM {from_clause}
        WHERE is_training_target_valid = TRUE
          AND is_primary_training_eligible = TRUE
          AND aq_value IS NOT NULL
        GROUP BY station_id, parameter_name, season_code, hour_ist
        """
    )
    return int(con.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0])


def build_predictions_sql(
    eval_source: str,
    protocol: str,
    split_name: str,
    climatology_table: str = "climatology_lookup",
    source_is_parquet: bool = True,
) -> str:
    """Return SQL producing long-format baseline predictions for an evaluation split.

    Preserves all rows (including QA-ineligible rows) and leaves missing
    predictions as NULL without zero-filling or cross-group fallback.
    """
    from_clause = f"read_parquet('{eval_source}')" if source_is_parquet else eval_source
    return f"""
        WITH base AS (
            SELECT
                '{protocol}' AS protocol,
                '{split_name}' AS split,
                e.weather_model,
                e.station_id,
                e.parameter_name,
                e.valid_timestamp_ist,
                e.origin_timestamp_nominal_ist,
                e.lead_hours_nominal,
                e.aq_value,
                e.is_training_target_valid,
                e.is_primary_training_eligible,
                e.aq_origin_lag_0h,
                e.aq_roll_mean_24h,
                e.aq_roll_mean_168h,
                c.climatology_pred
            FROM {from_clause} AS e
            LEFT JOIN {climatology_table} AS c
              ON e.station_id = c.station_id
             AND e.parameter_name = c.parameter_name
             AND e.season_code = c.season_code
             AND e.hour_ist = c.hour_ist
        )
        SELECT
            protocol, split, weather_model, 'origin_persistence' AS baseline_name,
            station_id, parameter_name, valid_timestamp_ist, origin_timestamp_nominal_ist,
            lead_hours_nominal, aq_value, aq_origin_lag_0h AS prediction,
            is_training_target_valid, is_primary_training_eligible
        FROM base
        UNION ALL
        SELECT
            protocol, split, weather_model, 'rolling_mean_24h' AS baseline_name,
            station_id, parameter_name, valid_timestamp_ist, origin_timestamp_nominal_ist,
            lead_hours_nominal, aq_value, aq_roll_mean_24h AS prediction,
            is_training_target_valid, is_primary_training_eligible
        FROM base
        UNION ALL
        SELECT
            protocol, split, weather_model, 'rolling_mean_168h' AS baseline_name,
            station_id, parameter_name, valid_timestamp_ist, origin_timestamp_nominal_ist,
            lead_hours_nominal, aq_value, aq_roll_mean_168h AS prediction,
            is_training_target_valid, is_primary_training_eligible
        FROM base
        UNION ALL
        SELECT
            protocol, split, weather_model, 'seasonal_diurnal_climatology' AS baseline_name,
            station_id, parameter_name, valid_timestamp_ist, origin_timestamp_nominal_ist,
            lead_hours_nominal, aq_value, climatology_pred AS prediction,
            is_training_target_valid, is_primary_training_eligible
        FROM base
        ORDER BY baseline_name, station_id, parameter_name, valid_timestamp_ist
    """
