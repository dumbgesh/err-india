"""Indian CPCB National Air Quality Index (IND-AQI) calculation and separation.

Implements the official CPCB NAQI methodology (CUPS/82/2014-15):
- Breakpoint interpolation: I = ((I_HI - I_LO) / (BP_HI - BP_LO)) * (C - BP_LO) + I_LO
- 24-hour averaging period for PM2.5 and PM10 (ug/m3) with >= 16 valid hourly readings.
- Official overall CPCB AQI requires >= 3 pollutants (including PM2.5 or PM10).
- Strictly separates observed 24h AQI from forecast-derived point-hour AQI proxies.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
import logging
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import duckdb

from src.config import AppConfig, load_app_config
from src.contracts import IST, format_ist_timestamp, parse_ist_timestamp
from src.models.live_inference import init_serving_db

DEFAULT_BREAKPOINTS_PATH = Path("config/cpcb_aqi_breakpoints.json")
logger = logging.getLogger(__name__)


class AQICalculationError(ValueError):
    """Raised when AQI inputs violate unit, range, or methodology requirements."""


@dataclass(frozen=True)
class SubIndexResult:
    parameter_name: str
    raw_concentration: float
    rounded_concentration: int
    sub_index: int | None
    category: str
    exceeds_defined_upper_breakpoint: bool
    status: str


@dataclass(frozen=True)
class ObservedAQIResult:
    station_id: str
    as_of_ist: str
    window_start_ist: str
    window_end_ist: str
    input_type: str
    is_official_cpcb_aqi: bool
    official_aqi: int | None
    official_category: str | None
    official_status: str
    aqi_scope: str
    pm_partial_sub_index: int | None
    pm_partial_category: str | None
    dominant_particulate_pollutant: str | None
    pm25_hours_count: int
    pm25_mean_24h: float | None
    pm25_sub_index: int | None
    pm25_category: str | None
    pm10_hours_count: int
    pm10_mean_24h: float | None
    pm10_sub_index: int | None
    pm10_category: str | None
    notes: str | None = None


@dataclass(frozen=True)
class ForecastAQIProxyResult:
    inference_run_id: str
    feature_run_id: str
    forecast_run_id: str
    station_id: str
    horizon_hours: int
    forecast_origin_ist: str
    valid_timestamp_ist: str
    input_type: str
    aqi_mode: str
    is_official_cpcb_aqi: bool
    official_aqi: None
    aqi_scope: str
    pm_partial_sub_index_proxy: int | None
    pm_partial_category_proxy: str | None
    dominant_particulate_pollutant: str | None
    pm25_pred: float | None
    pm25_sub_index_proxy: int | None
    pm25_category_proxy: str | None
    pm10_pred: float | None
    pm10_sub_index_proxy: int | None
    pm10_category_proxy: str | None
    reliability_tier: str


def round_half_up(val: float) -> int:
    return int(Decimal(str(val)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def load_cpcb_breakpoints(path: Path = DEFAULT_BREAKPOINTS_PATH) -> dict[str, Any]:
    if not path.exists():
        raise AQICalculationError(f"Missing CPCB breakpoints config: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def compute_pollutant_subindex(
    parameter_name: str,
    concentration: float,
    *,
    unit: str = "ug/m3",
    breakpoints_cfg: Mapping[str, Any] | None = None,
) -> SubIndexResult:
    """Compute CPCB sub-index using piecewise-linear breakpoint interpolation."""
    cfg = breakpoints_cfg if breakpoints_cfg is not None else load_cpcb_breakpoints()
    pollutants_cfg = cfg.get("pollutants", {})
    if parameter_name not in pollutants_cfg:
        raise AQICalculationError(f"Unsupported CPCB AQI pollutant: {parameter_name!r}")

    p_cfg = pollutants_cfg[parameter_name]
    expected_unit = str(p_cfg["unit"])
    if unit != expected_unit:
        raise AQICalculationError(
            f"Unit mismatch for {parameter_name}: expected '{expected_unit}', got '{unit}'"
        )

    if isinstance(concentration, bool) or not isinstance(concentration, (int, float)):
        raise AQICalculationError(f"Invalid concentration type for {parameter_name}: {concentration!r}")
    c_float = float(concentration)
    if math.isnan(c_float) or math.isinf(c_float) or c_float < 0.0:
        raise AQICalculationError(
            f"Concentration for {parameter_name} must be finite and >= 0, got {concentration!r}"
        )

    c_rounded = round_half_up(c_float)
    upper_unbounded = int(p_cfg["upper_unbounded_above"])
    if c_rounded > upper_unbounded:
        return SubIndexResult(
            parameter_name=parameter_name,
            raw_concentration=c_float,
            rounded_concentration=c_rounded,
            sub_index=None,
            category="Severe",
            exceeds_defined_upper_breakpoint=True,
            status="above_upper_breakpoint",
        )

    for band in p_cfg["breakpoints"]:
        bp_lo = int(band["bp_lo"])
        bp_hi = int(band["bp_hi"])
        i_lo = int(band["i_lo"])
        i_hi = int(band["i_hi"])
        if bp_lo <= c_rounded <= bp_hi:
            if bp_hi == bp_lo:
                idx = i_lo
            else:
                raw_idx = ((i_hi - i_lo) / (bp_hi - bp_lo)) * (c_rounded - bp_lo) + i_lo
                idx = round_half_up(raw_idx)
            return SubIndexResult(
                parameter_name=parameter_name,
                raw_concentration=c_float,
                rounded_concentration=c_rounded,
                sub_index=idx,
                category=str(band["category"]),
                exceeds_defined_upper_breakpoint=False,
                status="valid",
            )

    raise AQICalculationError(
        f"No breakpoint matched for {parameter_name} rounded={c_rounded}"
    )


def category_for_aqi(aqi_value: int | None) -> str | None:
    if aqi_value is None:
        return None
    if aqi_value <= 50:
        return "Good"
    if aqi_value <= 100:
        return "Satisfactory"
    if aqi_value <= 200:
        return "Moderate"
    if aqi_value <= 300:
        return "Poor"
    if aqi_value <= 400:
        return "Very Poor"
    return "Severe"


def evaluate_overall_cpcb_aqi(
    sub_indices: Mapping[str, SubIndexResult],
    *,
    min_pollutants: int = 3,
    mandatory_particulates: Sequence[str] = ("PM2.5", "PM10"),
) -> dict[str, Any]:
    """Evaluate official CPCB overall AQI eligibility and particulate partial indicator."""
    numeric_valid = {
        k: v for k, v in sub_indices.items() if v.sub_index is not None
    }
    severe_exceeding = {
        k: v for k, v in sub_indices.items() if v.exceeds_defined_upper_breakpoint
    }
    eligible_pollutants = set(numeric_valid.keys()) | set(severe_exceeding.keys())
    has_particulate = any(p in eligible_pollutants for p in mandatory_particulates)

    official_eligible = len(numeric_valid) >= min_pollutants and has_particulate
    official_aqi: int | None = None
    official_category: str | None = None
    dominant_official: str | None = None

    if official_eligible:
        dominant_official = max(
            numeric_valid.keys(), key=lambda p: int(numeric_valid[p].sub_index)  # type: ignore[arg-type]
        )
        official_aqi = int(numeric_valid[dominant_official].sub_index)  # type: ignore[assignment]
        official_category = category_for_aqi(official_aqi)
        official_status = "official_cpcb_aqi_eligible"
    elif not has_particulate:
        official_status = "missing_mandatory_particulate_pollutant"
    elif severe_exceeding and len(eligible_pollutants) >= min_pollutants:
        official_status = "exceeds_defined_upper_breakpoint"
    else:
        official_status = "insufficient_pollutants_for_official_cpcb_aqi"

    pm_numeric = {
        p: numeric_valid[p] for p in ("PM2.5", "PM10") if p in numeric_valid
    }
    pm_severe = {
        p: severe_exceeding[p] for p in ("PM2.5", "PM10") if p in severe_exceeding
    }

    if pm_severe:
        dom_pm = next(iter(sorted(pm_severe.keys())))
        pm_partial_idx = None
        pm_partial_cat = "Severe"
        aqi_scope = "severe_above_upper_breakpoint"
    elif len(pm_numeric) == 2:
        dom_pm = max(pm_numeric.keys(), key=lambda p: int(pm_numeric[p].sub_index))  # type: ignore[arg-type]
        pm_partial_idx = int(pm_numeric[dom_pm].sub_index)  # type: ignore[assignment]
        pm_partial_cat = category_for_aqi(pm_partial_idx)
        aqi_scope = "particulate_2_pollutant_partial"
    elif len(pm_numeric) == 1:
        dom_pm = next(iter(pm_numeric.keys()))
        pm_partial_idx = int(pm_numeric[dom_pm].sub_index)  # type: ignore[assignment]
        pm_partial_cat = category_for_aqi(pm_partial_idx)
        aqi_scope = "single_pollutant_partial"
    else:
        dom_pm = None
        pm_partial_idx = None
        pm_partial_cat = None
        aqi_scope = "unavailable"

    return {
        "official_eligible": official_eligible,
        "official_aqi": official_aqi,
        "official_category": official_category,
        "official_status": official_status,
        "dominant_official_pollutant": dominant_official,
        "aqi_scope": aqi_scope,
        "pm_partial_sub_index": pm_partial_idx,
        "pm_partial_category": pm_partial_cat,
        "dominant_particulate_pollutant": dom_pm,
    }


def compute_observed_24h_aqi(
    config: AppConfig,
    *,
    as_of_ist: datetime | None = None,
    breakpoints_cfg: Mapping[str, Any] | None = None,
) -> list[ObservedAQIResult]:
    """Compute observed 24h CPCB particulate sub-indices from live AQ DuckDB."""
    cfg = breakpoints_cfg if breakpoints_cfg is not None else load_cpcb_breakpoints()
    min_hours = int(cfg.get("min_hourly_observations_24h", 16))
    min_pollutants = int(cfg.get("min_pollutants_official_aqi", 3))

    end_dt = parse_ist_timestamp(as_of_ist or datetime.now(tz=IST))
    start_dt = end_dt - timedelta(hours=23)
    start_str = format_ist_timestamp(start_dt)
    end_str = format_ist_timestamp(end_dt)
    as_of_str = end_str

    aq_db = config.storage["live_aq_db"]
    if not aq_db.exists():
        raise AQICalculationError(f"Missing live AQ DuckDB: {aq_db}")

    conn = duckdb.connect(str(aq_db), read_only=True)
    results: list[ObservedAQIResult] = []
    try:
        for st in config.stations:
            sub_indices: dict[str, SubIndexResult] = {}
            stats: dict[str, tuple[int, float | None, int | None, str | None]] = {}

            for param in ("PM2.5", "PM10"):
                rows = conn.execute(
                    """
                    SELECT value, unit
                    FROM aq_observations
                    WHERE station_id = ?
                      AND parameter_name = ?
                      AND valid_timestamp_ist >= ?
                      AND valid_timestamp_ist <= ?
                      AND value IS NOT NULL
                      AND qa_category NOT IN ('confirmed_invalid', 'strongly_suspicious');
                    """,
                    [st.station_id, param, start_str, end_str],
                ).fetchall()

                valid_vals: list[float] = []
                for val, unit in rows:
                    if unit != "ug/m3":
                        raise AQICalculationError(
                            f"Unexpected unit '{unit}' in aq_observations for {st.station_id} {param}"
                        )
                    valid_vals.append(float(val))

                n_hrs = len(valid_vals)
                if n_hrs >= min_hours:
                    mean_val = sum(valid_vals) / n_hrs
                    sub = compute_pollutant_subindex(
                        param, mean_val, unit="ug/m3", breakpoints_cfg=cfg
                    )
                    sub_indices[param] = sub
                    stats[param] = (n_hrs, round(mean_val, 3), sub.sub_index, sub.category)
                else:
                    stats[param] = (n_hrs, None, None, None)

            overall = evaluate_overall_cpcb_aqi(
                sub_indices, min_pollutants=min_pollutants
            )
            pm25_n, pm25_m, pm25_i, pm25_c = stats["PM2.5"]
            pm10_n, pm10_m, pm10_i, pm10_c = stats["PM10"]

            results.append(
                ObservedAQIResult(
                    station_id=st.station_id,
                    as_of_ist=as_of_str,
                    window_start_ist=start_str,
                    window_end_ist=end_str,
                    input_type="observed_24h_mean",
                    is_official_cpcb_aqi=overall["official_eligible"],
                    official_aqi=overall["official_aqi"],
                    official_category=overall["official_category"],
                    official_status=overall["official_status"],
                    aqi_scope=overall["aqi_scope"],
                    pm_partial_sub_index=overall["pm_partial_sub_index"],
                    pm_partial_category=overall["pm_partial_category"],
                    dominant_particulate_pollutant=overall["dominant_particulate_pollutant"],
                    pm25_hours_count=pm25_n,
                    pm25_mean_24h=pm25_m,
                    pm25_sub_index=pm25_i,
                    pm25_category=pm25_c,
                    pm10_hours_count=pm10_n,
                    pm10_mean_24h=pm10_m,
                    pm10_sub_index=pm10_i,
                    pm10_category=pm10_c,
                    notes=f"min_hours_required={min_hours};min_pollutants_official={min_pollutants}",
                )
            )
    finally:
        conn.close()

    return results


def compute_forecast_experimental_aqi(
    config: AppConfig,
    *,
    inference_run_id: str | None = None,
    breakpoints_cfg: Mapping[str, Any] | None = None,
) -> list[ForecastAQIProxyResult]:
    """Compute experimental point-hour sub-index proxies from forecast predictions."""
    cfg = breakpoints_cfg if breakpoints_cfg is not None else load_cpcb_breakpoints()
    serving_db = config.storage["serving_db"]
    if not serving_db.exists():
        raise AQICalculationError(f"Missing serving DuckDB: {serving_db}")

    conn = duckdb.connect(str(serving_db), read_only=True)
    try:
        if inference_run_id is None:
            row = conn.execute(
                """
                SELECT inference_run_id
                FROM inference_runs
                WHERE status = 'success'
                ORDER BY generated_at_ist DESC
                LIMIT 1;
                """
            ).fetchone()
            if not row:
                raise AQICalculationError("No successful inference_run_id found in serving DB.")
            selected_inf_id = str(row[0])
        else:
            selected_inf_id = inference_run_id

        pred_rows = conn.execute(
            """
            SELECT station_id, parameter_name, horizon_hours, forecast_origin_ist,
                   valid_timestamp_ist, prediction_value, unit, availability_status,
                   reliability_tier, feature_run_id, source_weather_run_id
            FROM aq_predictions
            WHERE inference_run_id = ?
            ORDER BY station_id, horizon_hours, parameter_name;
            """,
            [selected_inf_id],
        ).fetchall()
    finally:
        conn.close()

    if not pred_rows:
        raise AQICalculationError(f"No predictions found for inference_run_id='{selected_inf_id}'")

    grouped: dict[tuple[str, int], dict[str, Any]] = {}
    for r in pred_rows:
        key = (str(r[0]), int(r[2]))
        grp = grouped.setdefault(
            key,
            {
                "station_id": str(r[0]),
                "horizon_hours": int(r[2]),
                "forecast_origin_ist": str(r[3]),
                "valid_timestamp_ist": str(r[4]),
                "feature_run_id": str(r[9]),
                "forecast_run_id": str(r[10]),
                "preds": {},
                "tiers": [],
            },
        )
        grp["tiers"].append(str(r[8]))
        if r[7] == "available" and r[5] is not None:
            if r[6] != "ug/m3":
                raise AQICalculationError(f"Unexpected prediction unit: {r[6]!r}")
            # Guard against negative unclipped ML prediction by clamping only for AQI proxy? No: reject/mark unavailable if < 0
            grp["preds"][str(r[1])] = float(r[5])

    results: list[ForecastAQIProxyResult] = []
    tier_rank = {"unavailable": 0, "low": 1, "moderate": 2, "high": 3}

    for (_sid, _h), grp in sorted(grouped.items()):
        sub_indices: dict[str, SubIndexResult] = {}
        pm_vals: dict[str, tuple[float | None, int | None, str | None]] = {}

        for param in ("PM2.5", "PM10"):
            pred_val = grp["preds"].get(param)
            if pred_val is not None and pred_val >= 0.0:
                sub = compute_pollutant_subindex(
                    param, pred_val, unit="ug/m3", breakpoints_cfg=cfg
                )
                sub_indices[param] = sub
                pm_vals[param] = (round(pred_val, 3), sub.sub_index, sub.category)
            else:
                pm_vals[param] = (round(pred_val, 3) if pred_val is not None else None, None, None)

        overall = evaluate_overall_cpcb_aqi(sub_indices, min_pollutants=3)
        worst_tier = min(grp["tiers"], key=lambda t: tier_rank.get(t, 0)) if grp["tiers"] else "unavailable"
        pm25_v, pm25_i, pm25_c = pm_vals["PM2.5"]
        pm10_v, pm10_i, pm10_c = pm_vals["PM10"]

        results.append(
            ForecastAQIProxyResult(
                inference_run_id=selected_inf_id,
                feature_run_id=grp["feature_run_id"],
                forecast_run_id=grp["forecast_run_id"],
                station_id=grp["station_id"],
                horizon_hours=grp["horizon_hours"],
                forecast_origin_ist=grp["forecast_origin_ist"],
                valid_timestamp_ist=grp["valid_timestamp_ist"],
                input_type="forecast_point_hour_proxy",
                aqi_mode="instantaneous_subindex_proxy",
                is_official_cpcb_aqi=False,
                official_aqi=None,
                aqi_scope=overall["aqi_scope"],
                pm_partial_sub_index_proxy=overall["pm_partial_sub_index"],
                pm_partial_category_proxy=overall["pm_partial_category"],
                dominant_particulate_pollutant=overall["dominant_particulate_pollutant"],
                pm25_pred=pm25_v,
                pm25_sub_index_proxy=pm25_i,
                pm25_category_proxy=pm25_c,
                pm10_pred=pm10_v,
                pm10_sub_index_proxy=pm10_i,
                pm10_category_proxy=pm10_c,
                reliability_tier=worst_tier,
            )
        )

    return results


def persist_aqi_results(
    config: AppConfig,
    *,
    observed_results: Sequence[ObservedAQIResult] = (),
    forecast_results: Sequence[ForecastAQIProxyResult] = (),
) -> tuple[int, int]:
    """Persist observed AQI snapshots and forecast AQI proxies separately in serving_db."""
    serving_db = config.storage["serving_db"]
    serving_db.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect(str(serving_db))
    try:
        init_serving_db(conn)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS observed_aqi_snapshots (
                obs_aqi_key VARCHAR PRIMARY KEY,
                station_id VARCHAR NOT NULL,
                as_of_ist VARCHAR NOT NULL,
                window_start_ist VARCHAR NOT NULL,
                window_end_ist VARCHAR NOT NULL,
                input_type VARCHAR NOT NULL,
                is_official_cpcb_aqi BOOLEAN NOT NULL,
                official_aqi INTEGER,
                official_category VARCHAR,
                official_status VARCHAR NOT NULL,
                aqi_scope VARCHAR NOT NULL,
                pm_partial_sub_index INTEGER,
                pm_partial_category VARCHAR,
                dominant_particulate_pollutant VARCHAR,
                pm25_hours_count INTEGER NOT NULL,
                pm25_mean_24h DOUBLE,
                pm25_sub_index INTEGER,
                pm25_category VARCHAR,
                pm10_hours_count INTEGER NOT NULL,
                pm10_mean_24h DOUBLE,
                pm10_sub_index INTEGER,
                pm10_category VARCHAR,
                notes VARCHAR
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS forecast_aqi_proxies (
                forecast_aqi_key VARCHAR PRIMARY KEY,
                inference_run_id VARCHAR NOT NULL,
                feature_run_id VARCHAR NOT NULL,
                forecast_run_id VARCHAR NOT NULL,
                station_id VARCHAR NOT NULL,
                horizon_hours INTEGER NOT NULL,
                forecast_origin_ist VARCHAR NOT NULL,
                valid_timestamp_ist VARCHAR NOT NULL,
                input_type VARCHAR NOT NULL,
                aqi_mode VARCHAR NOT NULL,
                is_official_cpcb_aqi BOOLEAN NOT NULL,
                official_aqi INTEGER,
                aqi_scope VARCHAR NOT NULL,
                pm_partial_sub_index_proxy INTEGER,
                pm_partial_category_proxy VARCHAR,
                dominant_particulate_pollutant VARCHAR,
                pm25_pred DOUBLE,
                pm25_sub_index_proxy INTEGER,
                pm25_category_proxy VARCHAR,
                pm10_pred DOUBLE,
                pm10_sub_index_proxy INTEGER,
                pm10_category_proxy VARCHAR,
                reliability_tier VARCHAR NOT NULL
            );
            """
        )
        conn.execute("BEGIN TRANSACTION;")
        try:
            if observed_results:
                conn.executemany(
                    "INSERT OR REPLACE INTO observed_aqi_snapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                    [
                        (
                            f"{r.station_id}|{r.as_of_ist}",
                            r.station_id,
                            r.as_of_ist,
                            r.window_start_ist,
                            r.window_end_ist,
                            r.input_type,
                            r.is_official_cpcb_aqi,
                            r.official_aqi,
                            r.official_category,
                            r.official_status,
                            r.aqi_scope,
                            r.pm_partial_sub_index,
                            r.pm_partial_category,
                            r.dominant_particulate_pollutant,
                            r.pm25_hours_count,
                            r.pm25_mean_24h,
                            r.pm25_sub_index,
                            r.pm25_category,
                            r.pm10_hours_count,
                            r.pm10_mean_24h,
                            r.pm10_sub_index,
                            r.pm10_category,
                            r.notes,
                        )
                        for r in observed_results
                    ],
                )
            if forecast_results:
                conn.executemany(
                    "INSERT OR REPLACE INTO forecast_aqi_proxies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                    [
                        (
                            f"{r.forecast_origin_ist}|{r.station_id}|{r.horizon_hours}|{r.forecast_run_id}",
                            r.inference_run_id,
                            r.feature_run_id,
                            r.forecast_run_id,
                            r.station_id,
                            r.horizon_hours,
                            r.forecast_origin_ist,
                            r.valid_timestamp_ist,
                            r.input_type,
                            r.aqi_mode,
                            r.is_official_cpcb_aqi,
                            r.official_aqi,
                            r.aqi_scope,
                            r.pm_partial_sub_index_proxy,
                            r.pm_partial_category_proxy,
                            r.dominant_particulate_pollutant,
                            r.pm25_pred,
                            r.pm25_sub_index_proxy,
                            r.pm25_category_proxy,
                            r.pm10_pred,
                            r.pm10_sub_index_proxy,
                            r.pm10_category_proxy,
                            r.reliability_tier,
                        )
                        for r in forecast_results
                    ],
                )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        return len(observed_results), len(forecast_results)
    finally:
        conn.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compute observed 24h AQI and forecast AQI proxies.")
    parser.add_argument("--as-of-ist", type=str, default=None)
    parser.add_argument("--inference-run-id", type=str, default=None)
    args = parser.parse_args(argv)

    cfg = load_app_config(require_secrets=False, require_openaq_secret=False)
    as_of_dt = parse_ist_timestamp(args.as_of_ist, assume_ist=False) if args.as_of_ist else None

    obs_res = compute_observed_24h_aqi(cfg, as_of_ist=as_of_dt)
    fc_res = compute_forecast_experimental_aqi(cfg, inference_run_id=args.inference_run_id)
    n_obs, n_fc = persist_aqi_results(
        cfg, observed_results=obs_res, forecast_results=fc_res
    )
    print(
        json.dumps(
            {
                "observed_persisted": n_obs,
                "forecast_proxies_persisted": n_fc,
                "observed": [
                    {
                        "station_id": r.station_id,
                        "is_official_cpcb_aqi": r.is_official_cpcb_aqi,
                        "official_status": r.official_status,
                        "aqi_scope": r.aqi_scope,
                        "pm_partial_sub_index": r.pm_partial_sub_index,
                        "dominant": r.dominant_particulate_pollutant,
                        "pm25_hours": r.pm25_hours_count,
                        "pm10_hours": r.pm10_hours_count,
                    }
                    for r in obs_res
                ],
                "forecast_proxies": [
                    {
                        "station_id": r.station_id,
                        "horizon_hours": r.horizon_hours,
                        "aqi_mode": r.aqi_mode,
                        "is_official_cpcb_aqi": r.is_official_cpcb_aqi,
                        "aqi_scope": r.aqi_scope,
                        "pm_partial_sub_index_proxy": r.pm_partial_sub_index_proxy,
                        "dominant": r.dominant_particulate_pollutant,
                        "reliability_tier": r.reliability_tier,
                    }
                    for r in fc_res
                ],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
