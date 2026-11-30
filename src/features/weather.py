"""Meteorological feature transformations preserving NULL values and elapsed-time windows."""

WEATHER_RAW_COLS = [
    "temperature_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "wind_direction_10m",
    "precipitation",
    "surface_pressure",
    "cloud_cover",
]

WEATHER_DERIVED_COLS = [
    "wind_u",
    "wind_v",
    "dew_point_approx_c",
    "vpd_hpa",
    "pressure_tendency_3h",
    "temp_change_3h",
    "precip_roll_sum_6h",
]

WEATHER_FEATURE_COLS = WEATHER_RAW_COLS + WEATHER_DERIVED_COLS


def build_weather_features_cte(
    source_relation: str,
    ts_col: str = "timestamp_ist",
    include_lead: bool = False,
) -> str:
    """
    Return a DuckDB CTE computing derived weather features on `source_relation`.
    - wind_u, wind_v use meteorological wind direction convention.
    - dew_point_approx_c uses the Magnus formula (a=17.625, b=243.04 C).
    - vpd_hpa uses saturation vapour pressure and relative humidity.
    - pressure_tendency_3h & temp_change_3h match exact t - 3h timestamps.
    - precip_roll_sum_6h sums 6 consecutive hours [t-5h, t] only when COUNT(precipitation) = 6.
    """
    lead_col = ", w.lead_hours_nominal" if include_lead else ""
    part_cols = "w.grid_id, w.lead_hours_nominal" if include_lead else "w.grid_id"
    lead_join = "AND w.lead_hours_nominal = w3.lead_hours_nominal" if include_lead else ""

    return f"""
    weather_with_dynamics AS (
        SELECT
            w.grid_id{lead_col},
            w.{ts_col} AS weather_ts_ist,
            w.grid_lat,
            w.grid_lon,
            w.model AS weather_model,
            w.source AS weather_source,
            w.temperature_2m,
            w.relative_humidity_2m,
            w.wind_speed_10m,
            w.wind_direction_10m,
            w.precipitation,
            w.surface_pressure,
            w.cloud_cover,
            CASE
                WHEN w.wind_speed_10m IS NOT NULL AND w.wind_direction_10m IS NOT NULL
                THEN -w.wind_speed_10m * SIN(RADIANS(w.wind_direction_10m))
                ELSE NULL
            END AS wind_u,
            CASE
                WHEN w.wind_speed_10m IS NOT NULL AND w.wind_direction_10m IS NOT NULL
                THEN -w.wind_speed_10m * COS(RADIANS(w.wind_direction_10m))
                ELSE NULL
            END AS wind_v,
            CASE
                WHEN w.temperature_2m IS NOT NULL
                 AND w.relative_humidity_2m IS NOT NULL
                 AND w.relative_humidity_2m > 0.0
                THEN (
                    243.04 * (
                        LN(w.relative_humidity_2m / 100.0)
                        + (17.625 * w.temperature_2m) / (243.04 + w.temperature_2m)
                    )
                ) / (
                    17.625 - (
                        LN(w.relative_humidity_2m / 100.0)
                        + (17.625 * w.temperature_2m) / (243.04 + w.temperature_2m)
                    )
                )
                ELSE NULL
            END AS dew_point_approx_c,
            CASE
                WHEN w.temperature_2m IS NOT NULL AND w.relative_humidity_2m IS NOT NULL
                THEN 6.1094 * EXP((17.625 * w.temperature_2m) / (243.04 + w.temperature_2m))
                     * (1.0 - w.relative_humidity_2m / 100.0)
                ELSE NULL
            END AS vpd_hpa,
            w.surface_pressure - w3.surface_pressure AS pressure_tendency_3h,
            w.temperature_2m - w3.temperature_2m AS temp_change_3h,
            CASE
                WHEN COUNT(w.precipitation) OVER (
                    PARTITION BY {part_cols}
                    ORDER BY w.{ts_col}
                    RANGE BETWEEN INTERVAL '5 hours' PRECEDING AND CURRENT ROW
                ) = 6
                THEN SUM(w.precipitation) OVER (
                    PARTITION BY {part_cols}
                    ORDER BY w.{ts_col}
                    RANGE BETWEEN INTERVAL '5 hours' PRECEDING AND CURRENT ROW
                )
                ELSE NULL
            END AS precip_roll_sum_6h
        FROM {source_relation} w
        LEFT JOIN {source_relation} w3
          ON w.grid_id = w3.grid_id
         {lead_join}
         AND w3.{ts_col} = w.{ts_col} - INTERVAL '3 hours'
    )
    """
