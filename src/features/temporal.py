"""Temporal calendar and cyclical feature expressions for naive IST timestamps."""

TEMPORAL_FEATURE_COLS = [
    "hour_ist",
    "day_of_week",
    "is_weekend",
    "month",
    "season_code",
    "hour_sin",
    "hour_cos",
    "dow_sin",
    "dow_cos",
    "month_sin",
    "month_cos",
]


def temporal_select_sql(ts_col: str = "valid_timestamp_ist") -> str:
    """
    Return DuckDB SQL select expressions for naive IST temporal features.
    day_of_week uses 0=Monday .. 6=Sunday via (ISODOW - 1).
    season_code: 0=Winter (12,1,2), 1=Pre-Monsoon (3,4,5), 2=Monsoon (6,7,8,9), 3=Post-Monsoon (10,11).
    """
    return f"""
        CAST(EXTRACT(HOUR FROM {ts_col}) AS INTEGER) AS hour_ist,
        CAST(ISODOW({ts_col}) - 1 AS INTEGER) AS day_of_week,
        CAST((ISODOW({ts_col}) - 1) >= 5 AS BOOLEAN) AS is_weekend,
        CAST(EXTRACT(MONTH FROM {ts_col}) AS INTEGER) AS month,
        CAST(
            CASE
                WHEN EXTRACT(MONTH FROM {ts_col}) IN (12, 1, 2) THEN 0
                WHEN EXTRACT(MONTH FROM {ts_col}) IN (3, 4, 5) THEN 1
                WHEN EXTRACT(MONTH FROM {ts_col}) IN (6, 7, 8, 9) THEN 2
                ELSE 3
            END
        AS INTEGER) AS season_code,
        SIN(2.0 * PI() * EXTRACT(HOUR FROM {ts_col}) / 24.0) AS hour_sin,
        COS(2.0 * PI() * EXTRACT(HOUR FROM {ts_col}) / 24.0) AS hour_cos,
        SIN(2.0 * PI() * (ISODOW({ts_col}) - 1) / 7.0) AS dow_sin,
        COS(2.0 * PI() * (ISODOW({ts_col}) - 1) / 7.0) AS dow_cos,
        SIN(2.0 * PI() * (EXTRACT(MONTH FROM {ts_col}) - 1) / 12.0) AS month_sin,
        COS(2.0 * PI() * (EXTRACT(MONTH FROM {ts_col}) - 1) / 12.0) AS month_cos
    """
