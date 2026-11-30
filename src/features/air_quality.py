"""Elapsed-time air-quality lag and rolling feature builders without future leakage."""

AQ_FEATURE_COLS = [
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


def build_aq_origin_features_cte(aq_source_relation: str, lead_hours: int) -> str:
    """
    Build DuckDB CTEs computing AQ lag and elapsed-time rolling predictors strictly
    at or before t_origin = valid_timestamp_ist - lead_hours.

    Only observations with BOTH is_training_target_valid = TRUE AND
    is_primary_training_eligible = TRUE are used as AQ predictors.
    Evaluating windows over the union of target origins and eligible timestamps
    ensures elapsed-time windows work even when t_origin itself is missing/ineligible.
    """
    return f"""
    eligible_aq_predictors AS (
        SELECT
            station_id,
            parameter_name,
            valid_timestamp_ist AS obs_ts,
            aq_value
        FROM {aq_source_relation}
        WHERE is_training_target_valid = TRUE
          AND is_primary_training_eligible = TRUE
          AND aq_value IS NOT NULL
    ),
    target_origins AS (
        SELECT DISTINCT
            station_id,
            parameter_name,
            valid_timestamp_ist - INTERVAL '{lead_hours} hours' AS eval_ts
        FROM {aq_source_relation}
    ),
    eval_timeline AS (
        SELECT
            COALESCE(o.station_id, e.station_id) AS station_id,
            COALESCE(o.parameter_name, e.parameter_name) AS parameter_name,
            COALESCE(o.eval_ts, e.obs_ts) AS eval_ts,
            e.aq_value AS eligible_val
        FROM target_origins o
        FULL OUTER JOIN eligible_aq_predictors e
          ON o.station_id = e.station_id
         AND o.parameter_name = e.parameter_name
         AND o.eval_ts = e.obs_ts
    ),
    eligible_aq_rolling AS (
        SELECT
            station_id,
            parameter_name,
            eval_ts,
            AVG(eligible_val) OVER (
                PARTITION BY station_id, parameter_name
                ORDER BY eval_ts
                RANGE BETWEEN INTERVAL '23 hours' PRECEDING AND CURRENT ROW
            ) AS roll_mean_24h,
            STDDEV_SAMP(eligible_val) OVER (
                PARTITION BY station_id, parameter_name
                ORDER BY eval_ts
                RANGE BETWEEN INTERVAL '23 hours' PRECEDING AND CURRENT ROW
            ) AS roll_std_24h,
            CAST(COUNT(eligible_val) OVER (
                PARTITION BY station_id, parameter_name
                ORDER BY eval_ts
                RANGE BETWEEN INTERVAL '23 hours' PRECEDING AND CURRENT ROW
            ) AS INTEGER) AS roll_count_24h,
            AVG(eligible_val) OVER (
                PARTITION BY station_id, parameter_name
                ORDER BY eval_ts
                RANGE BETWEEN INTERVAL '71 hours' PRECEDING AND CURRENT ROW
            ) AS roll_mean_72h,
            STDDEV_SAMP(eligible_val) OVER (
                PARTITION BY station_id, parameter_name
                ORDER BY eval_ts
                RANGE BETWEEN INTERVAL '71 hours' PRECEDING AND CURRENT ROW
            ) AS roll_std_72h,
            CAST(COUNT(eligible_val) OVER (
                PARTITION BY station_id, parameter_name
                ORDER BY eval_ts
                RANGE BETWEEN INTERVAL '71 hours' PRECEDING AND CURRENT ROW
            ) AS INTEGER) AS roll_count_72h,
            AVG(eligible_val) OVER (
                PARTITION BY station_id, parameter_name
                ORDER BY eval_ts
                RANGE BETWEEN INTERVAL '167 hours' PRECEDING AND CURRENT ROW
            ) AS roll_mean_168h,
            CAST(COUNT(eligible_val) OVER (
                PARTITION BY station_id, parameter_name
                ORDER BY eval_ts
                RANGE BETWEEN INTERVAL '167 hours' PRECEDING AND CURRENT ROW
            ) AS INTEGER) AS roll_count_168h
        FROM eval_timeline
    ),
    aq_with_origin_features AS (
        SELECT
            t.station_id,
            t.parameter_name,
            t.valid_timestamp_ist,
            t.valid_timestamp_ist - INTERVAL '{lead_hours} hours' AS origin_timestamp_nominal_ist,
            t.aq_value,
            t.qa_category,
            t.qa_reason,
            t.is_training_target_valid,
            t.is_primary_training_eligible,
            l0.aq_value AS aq_origin_lag_0h,
            l1.aq_value AS aq_origin_lag_1h,
            l24.aq_value AS aq_origin_lag_24h,
            l48.aq_value AS aq_origin_lag_48h,
            l168.aq_value AS aq_origin_lag_168h,
            r.roll_mean_24h AS aq_roll_mean_24h,
            r.roll_std_24h AS aq_roll_std_24h,
            COALESCE(r.roll_count_24h, 0) AS aq_roll_count_24h,
            r.roll_mean_72h AS aq_roll_mean_72h,
            r.roll_std_72h AS aq_roll_std_72h,
            COALESCE(r.roll_count_72h, 0) AS aq_roll_count_72h,
            r.roll_mean_168h AS aq_roll_mean_168h,
            COALESCE(r.roll_count_168h, 0) AS aq_roll_count_168h,
            l0.aq_value - l24.aq_value AS aq_origin_diff_24h
        FROM {aq_source_relation} t
        LEFT JOIN eligible_aq_predictors l0
          ON t.station_id = l0.station_id
         AND t.parameter_name = l0.parameter_name
         AND l0.obs_ts = t.valid_timestamp_ist - INTERVAL '{lead_hours} hours'
        LEFT JOIN eligible_aq_predictors l1
          ON t.station_id = l1.station_id
         AND t.parameter_name = l1.parameter_name
         AND l1.obs_ts = t.valid_timestamp_ist - INTERVAL '{lead_hours + 1} hours'
        LEFT JOIN eligible_aq_predictors l24
          ON t.station_id = l24.station_id
         AND t.parameter_name = l24.parameter_name
         AND l24.obs_ts = t.valid_timestamp_ist - INTERVAL '{lead_hours + 24} hours'
        LEFT JOIN eligible_aq_predictors l48
          ON t.station_id = l48.station_id
         AND t.parameter_name = l48.parameter_name
         AND l48.obs_ts = t.valid_timestamp_ist - INTERVAL '{lead_hours + 48} hours'
        LEFT JOIN eligible_aq_predictors l168
          ON t.station_id = l168.station_id
         AND t.parameter_name = l168.parameter_name
         AND l168.obs_ts = t.valid_timestamp_ist - INTERVAL '{lead_hours + 168} hours'
        LEFT JOIN eligible_aq_rolling r
          ON t.station_id = r.station_id
         AND t.parameter_name = r.parameter_name
         AND r.eval_ts = t.valid_timestamp_ist - INTERVAL '{lead_hours} hours'
    )
    """
