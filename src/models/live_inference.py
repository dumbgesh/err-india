"""Production AQ forecast inference and routing over live feature vectors.

Connects ERR's frozen icon_global_backtest models (res_ctrl, abs_hgbr) and
verified baselines (rolling_mean_168h, origin_persistence) to
data/live/live_features.duckdb using config/routing_policy.json.

Persists versioned, idempotent station-level forecasts into isolated
data/live/forecasts_serving.duckdb without retraining, tuning, or modifying
historical datasets or model artifacts.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import logging
import math
from pathlib import Path
from typing import Any, Mapping, Sequence
import uuid

import duckdb
import joblib
import numpy as np

from src.config import AppConfig, load_app_config
from src.contracts import (
    IST,
    PredictionRecord,
    format_ist_timestamp,
    parse_ist_timestamp,
)
from src.features.weather import WEATHER_RAW_COLS
from src.models.model_utils import FORBIDDEN_PREDICTOR_COLS, sha256_file

SCHEMA_VERSION = 1
COMPONENT_NAME = "live_forecast_inference"
OPERATIONAL_PROTOCOL = "icon_global_backtest"

logger = logging.getLogger(__name__)


class LiveInferenceError(RuntimeError):
    """Raised when artifact checksum, schema, or forecast-run checks fail."""


@dataclass(frozen=True)
class LoadedModelArtifact:
    model_family: str
    horizon_hours: int
    parameter_name: str
    model_path: Path
    model_sha256: str
    feature_cols: tuple[str, ...]
    station_encoding: dict[str, int]
    estimator: Any


@dataclass(frozen=True)
class InferenceRunResult:
    inference_run_id: str
    feature_run_id: str
    forecast_origin_ist: str
    forecast_run_id: str
    generated_at_ist: str
    rows_evaluated: int
    available_predictions: int
    unavailable_predictions: int
    rows_inserted: int
    rows_updated: int
    status: str
    notes: str | None = None


def init_serving_db(conn: duckdb.DuckDBPyConnection) -> None:
    """Create isolated serving DuckDB tables if absent."""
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
        CREATE TABLE IF NOT EXISTS aq_predictions (
            prediction_key VARCHAR PRIMARY KEY,
            inference_run_id VARCHAR NOT NULL,
            feature_run_id VARCHAR NOT NULL,
            station_id VARCHAR NOT NULL,
            parameter_name VARCHAR NOT NULL,
            horizon_hours INTEGER NOT NULL,
            forecast_origin_ist VARCHAR NOT NULL,
            valid_timestamp_ist VARCHAR NOT NULL,
            prediction_value DOUBLE,
            unit VARCHAR NOT NULL,
            model_id VARCHAR NOT NULL,
            model_version VARCHAR NOT NULL,
            routing_decision VARCHAR NOT NULL,
            fallback_used VARCHAR,
            source_weather_run_id VARCHAR NOT NULL,
            aq_freshness_status VARCHAR NOT NULL,
            aq_roll_mean_168h_available BOOLEAN NOT NULL,
            aq_history_sufficient BOOLEAN NOT NULL,
            missing_features_json VARCHAR NOT NULL,
            generated_at_ist VARCHAR NOT NULL,
            availability_status VARCHAR NOT NULL,
            reliability_tier VARCHAR NOT NULL,
            reliability_reasons_json VARCHAR NOT NULL,
            shadow_model_id VARCHAR,
            shadow_prediction_value DOUBLE
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS inference_runs (
            inference_run_id VARCHAR PRIMARY KEY,
            feature_run_id VARCHAR NOT NULL,
            forecast_origin_ist VARCHAR NOT NULL,
            forecast_run_id VARCHAR NOT NULL,
            generated_at_ist VARCHAR NOT NULL,
            rows_evaluated INTEGER NOT NULL,
            available_predictions INTEGER NOT NULL,
            unavailable_predictions INTEGER NOT NULL,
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


def load_verified_icon_artifacts(
    config: AppConfig,
) -> dict[tuple[str, int, str], LoadedModelArtifact]:
    """Load and SHA-256-verify frozen icon_global_backtest models from manifests."""
    model_artifacts_cfg = config.routing_policy.get("model_artifacts", {})
    loaded: dict[tuple[str, int, str], LoadedModelArtifact] = {}

    for family_name in ("res_ctrl", "abs_hgbr"):
        fam_cfg = model_artifacts_cfg.get(family_name)
        if not fam_cfg:
            raise LiveInferenceError(f"Missing routing_policy.model_artifacts.{family_name}")
        manifest_path = Path(fam_cfg["manifest_path"])
        if not manifest_path.exists():
            raise LiveInferenceError(f"Missing experiment manifest: {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        feature_cols = tuple(manifest["feature_cols"])
        overlap = FORBIDDEN_PREDICTOR_COLS.intersection(feature_cols)
        if overlap:
            raise LiveInferenceError(f"Forbidden leakage cols in {family_name}: {sorted(overlap)}")

        expected_n = 38 if family_name == "res_ctrl" else 39
        if len(feature_cols) != expected_n:
            raise LiveInferenceError(
                f"Expected {expected_n} feature_cols for {family_name}, got {len(feature_cols)}"
            )
        if family_name == "res_ctrl" and "aq_roll_mean_168h" in feature_cols:
            raise LiveInferenceError("Residual model res_ctrl must not include aq_roll_mean_168h.")

        icon_entries = [
            m for m in manifest.get("models", []) if m.get("protocol") == OPERATIONAL_PROTOCOL
        ]
        if len(icon_entries) != 6:
            raise LiveInferenceError(
                f"Expected 6 {OPERATIONAL_PROTOCOL} models in {family_name}, found {len(icon_entries)}"
            )

        for entry in icon_entries:
            mpath = Path(entry["model_path"])
            if not mpath.exists():
                raise LiveInferenceError(f"Missing model artifact: {mpath}")
            actual_sha = sha256_file(mpath)
            if actual_sha != entry["model_sha256"]:
                raise LiveInferenceError(
                    f"SHA-256 mismatch for {mpath}: {actual_sha} != {entry['model_sha256']}"
                )
            loaded_obj = joblib.load(mpath)
            estimator = loaded_obj["model"] if isinstance(loaded_obj, dict) else loaded_obj
            if isinstance(loaded_obj, dict) and "feature_cols" in loaded_obj:
                if tuple(loaded_obj["feature_cols"]) != feature_cols:
                    raise LiveInferenceError(
                        f"Bundle feature_cols mismatch in {mpath}"
                    )
            horizon = int(entry["lead_hours_nominal"])
            param = str(entry["parameter_name"])
            loaded[(family_name, horizon, param)] = LoadedModelArtifact(
                model_family=family_name,
                horizon_hours=horizon,
                parameter_name=param,
                model_path=mpath,
                model_sha256=actual_sha,
                feature_cols=feature_cols,
                station_encoding={str(k): int(v) for k, v in entry["station_encoding"].items()},
                estimator=estimator,
            )

    return loaded


def _build_single_row_X(
    row: Mapping[str, Any],
    artifact: LoadedModelArtifact,
) -> np.ndarray:
    station_id = str(row["station_id"])
    if station_id not in artifact.station_encoding:
        raise LiveInferenceError(
            f"Station '{station_id}' missing from {artifact.model_family} station_encoding."
        )
    vals: list[float] = []
    for col in artifact.feature_cols:
        if col not in row:
            raise LiveInferenceError(f"Missing required feature column '{col}' in live features.")
        raw_v = row[col]
        if raw_v is None:
            vals.append(np.nan)
        elif isinstance(raw_v, bool):
            vals.append(1.0 if raw_v else 0.0)
        else:
            vals.append(float(raw_v))
    vals.append(float(artifact.station_encoding[station_id]))
    return np.asarray([vals], dtype=np.float64)


def _predict_with_model_id(
    model_id: str,
    row: Mapping[str, Any],
    artifacts: Mapping[tuple[str, int, str], LoadedModelArtifact],
) -> tuple[float | None, str]:
    horizon = int(row["horizon_hours"])
    param = str(row["parameter_name"])

    if model_id == "rolling_mean_168h":
        ref = row.get("aq_roll_mean_168h")
        if ref is None or (isinstance(ref, float) and math.isnan(ref)):
            return None, "baseline_rolling_mean_168h"
        return float(ref), "baseline_rolling_mean_168h"

    if model_id == "origin_persistence":
        lag0 = row.get("aq_origin_lag_0h")
        if lag0 is None or (isinstance(lag0, float) and math.isnan(lag0)):
            return None, "baseline_origin_persistence"
        return float(lag0), "baseline_origin_persistence"

    if model_id == "abs_hgbr":
        art = artifacts[("abs_hgbr", horizon, param)]
        X = _build_single_row_X(row, art)
        pred = float(art.estimator.predict(X)[0])
        return pred, f"sha256:{art.model_sha256[:12]}"

    if model_id == "res_ctrl":
        ref = row.get("aq_roll_mean_168h")
        if ref is None or (isinstance(ref, float) and math.isnan(ref)):
            return None, "missing_ref_cannot_reconstruct"
        art = artifacts[("res_ctrl", horizon, param)]
        X = _build_single_row_X(row, art)
        r_hat = float(art.estimator.predict(X)[0])
        return float(ref) + r_hat, f"sha256:{art.model_sha256[:12]}"

    raise LiveInferenceError(f"Unsupported model_id in routing_policy: '{model_id}'")


def _route_and_predict_row(
    row: Mapping[str, Any],
    route: Mapping[str, Any],
    artifacts: Mapping[tuple[str, int, str], LoadedModelArtifact],
) -> dict[str, Any]:
    freshness = str(row["aq_freshness_status"])
    history_ok = bool(row["aq_history_sufficient"])
    ref_ok = bool(row["aq_roll_mean_168h_available"]) and row.get("aq_roll_mean_168h") is not None
    lag0_missing = row.get("aq_origin_lag_0h") is None
    roll_count_168 = int(row.get("aq_roll_count_168h") or 0)
    all_wx_missing = all(row.get(c) is None for c in WEATHER_RAW_COLS)
    any_wx_missing = any(row.get(c) is None for c in WEATHER_RAW_COLS)

    reasons: list[str] = []

    # 1. Hard unavailability safeguards: disabled, offline, stale, or insufficient history
    if freshness in ("disabled", "offline", "stale") or not history_ok:
        if freshness in ("disabled", "offline"):
            reasons.append(f"aq_station_{freshness}")
        elif freshness == "stale":
            reasons.append("stale_aq_observations")
        if not history_ok:
            reasons.append("insufficient_station_history")
        return {
            "prediction_value": None,
            "model_id": "unavailable",
            "model_version": "none",
            "routing_decision": "unavailable_station_or_history",
            "fallback_used": None,
            "availability_status": "unavailable",
            "reliability_tier": "unavailable",
            "reliability_reasons": tuple(reasons),
            "shadow_model_id": None,
            "shadow_prediction_value": None,
        }

    # 2. Missing all 7 weather variables -> missing_weather_fallback
    if all_wx_missing:
        fb_model = str(route["missing_weather_fallback"])
        pred, ver = _predict_with_model_id(fb_model, row, artifacts)
        reasons.append("weather_unavailable")
        if roll_count_168 < 168:
            reasons.append("partial_168h_window")
        if pred is None:
            reasons.append("fallback_prediction_unavailable")
            return {
                "prediction_value": None,
                "model_id": "unavailable",
                "model_version": "none",
                "routing_decision": f"fallback_failed:{fb_model}",
                "fallback_used": fb_model,
                "availability_status": "unavailable",
                "reliability_tier": "unavailable",
                "reliability_reasons": tuple(reasons),
                "shadow_model_id": None,
                "shadow_prediction_value": None,
            }
        return {
            "prediction_value": pred,
            "model_id": fb_model,
            "model_version": ver,
            "routing_decision": f"missing_weather_fallback:{fb_model}",
            "fallback_used": fb_model,
            "availability_status": "available",
            "reliability_tier": "low",
            "reliability_reasons": tuple(reasons),
            "shadow_model_id": None,
            "shadow_prediction_value": None,
        }

    # 3. Missing 168h reference -> missing_reference_fallback (abs_hgbr -> fallback_chain)
    if not ref_ok:
        fb_model = str(route["missing_reference_fallback"])
        pred, ver = _predict_with_model_id(fb_model, row, artifacts)
        reasons.append("missing_168h_reference")
        if any_wx_missing:
            reasons.append("partial_weather_missing")
        if pred is None:
            for alt in route.get("fallback_chain", []):
                pred, ver = _predict_with_model_id(str(alt), row, artifacts)
                if pred is not None:
                    fb_model = str(alt)
                    break
        if pred is None:
            reasons.append("fallback_prediction_unavailable")
            return {
                "prediction_value": None,
                "model_id": "unavailable",
                "model_version": "none",
                "routing_decision": "unavailable_missing_reference",
                "fallback_used": fb_model,
                "availability_status": "unavailable",
                "reliability_tier": "unavailable",
                "reliability_reasons": tuple(reasons),
                "shadow_model_id": None,
                "shadow_prediction_value": None,
            }
        return {
            "prediction_value": pred,
            "model_id": fb_model,
            "model_version": ver,
            "routing_decision": f"missing_reference_fallback:{fb_model}",
            "fallback_used": fb_model,
            "availability_status": "available",
            "reliability_tier": "low",
            "reliability_reasons": tuple(reasons),
            "shadow_model_id": None,
            "shadow_prediction_value": None,
        }

    # 4. Primary model execution (+ optional shadow_model)
    primary = str(route["primary_model"])
    chosen_model = primary
    fallback_used: str | None = None
    routing_decision = f"primary:{primary}"
    pred, ver = _predict_with_model_id(primary, row, artifacts)

    if pred is None:
        for alt in route.get("fallback_chain", []):
            alt_str = str(alt)
            pred, ver = _predict_with_model_id(alt_str, row, artifacts)
            if pred is not None:
                chosen_model = alt_str
                fallback_used = alt_str
                routing_decision = f"fallback:{alt_str}"
                reasons.append(f"primary_failed:{primary}")
                break

    if pred is None:
        reasons.append("all_routed_models_unavailable")
        return {
            "prediction_value": None,
            "model_id": "unavailable",
            "model_version": "none",
            "routing_decision": "unavailable_routing_exhausted",
            "fallback_used": fallback_used,
            "availability_status": "unavailable",
            "reliability_tier": "unavailable",
            "reliability_reasons": tuple(reasons),
            "shadow_model_id": None,
            "shadow_prediction_value": None,
        }

    if lag0_missing:
        reasons.append("missing_aq_origin_lag_0h")
    if roll_count_168 < 168:
        reasons.append("partial_168h_window")
    if any_wx_missing:
        reasons.append("partial_weather_missing")

    tier = "high" if not reasons else "moderate"
    if fallback_used is not None:
        tier = "low"

    shadow_id: str | None = route.get("shadow_model")
    shadow_val: float | None = None
    if shadow_id:
        shadow_val, _ = _predict_with_model_id(str(shadow_id), row, artifacts)

    return {
        "prediction_value": pred,
        "model_id": chosen_model,
        "model_version": ver,
        "routing_decision": routing_decision,
        "fallback_used": fallback_used,
        "availability_status": "available",
        "reliability_tier": tier,
        "reliability_reasons": tuple(reasons),
        "shadow_model_id": str(shadow_id) if shadow_id else None,
        "shadow_prediction_value": shadow_val,
    }


def run_live_inference(
    config: AppConfig,
    *,
    feature_run_id: str | None = None,
    artifacts: Mapping[tuple[str, int, str], LoadedModelArtifact] | None = None,
    now_ist: datetime | None = None,
) -> InferenceRunResult:
    """Run routed AQ forecast inference on live_features.duckdb and persist to serving_db."""
    features_db = config.storage["live_features_db"]
    serving_db = config.storage["serving_db"]
    if not features_db.exists():
        raise LiveInferenceError(f"Missing live features DuckDB: {features_db}")

    loaded_artifacts = artifacts if artifacts is not None else load_verified_icon_artifacts(config)
    route_map: dict[tuple[int, str], Mapping[str, Any]] = {
        (int(r["horizon_hours"]), str(r["parameter_name"])): r
        for r in config.routing_policy["routes"]
    }

    feat_conn = duckdb.connect(str(features_db), read_only=True)
    try:
        if feature_run_id is None:
            run_row = feat_conn.execute(
                """
                SELECT feature_run_id, forecast_origin_ist, forecast_run_id
                FROM live_feature_runs
                WHERE status = 'success'
                ORDER BY generated_at_ist DESC
                LIMIT 1;
                """
            ).fetchone()
            if not run_row:
                raise LiveInferenceError("No successful feature_run_id found in live_features.duckdb.")
            selected_feature_run_id = str(run_row[0])
        else:
            selected_feature_run_id = feature_run_id

        cur = feat_conn.execute(
            "SELECT * FROM live_model_features WHERE feature_run_id = ? ORDER BY station_id, parameter_name, horizon_hours;",
            [selected_feature_run_id],
        )
        col_names = [d[0] for d in cur.description]
        feat_rows = [dict(zip(col_names, r)) for r in cur.fetchall()]
    finally:
        feat_conn.close()

    if not feat_rows:
        raise LiveInferenceError(
            f"No feature rows found for feature_run_id='{selected_feature_run_id}'."
        )

    forecast_runs = {str(r["forecast_run_id"]) for r in feat_rows}
    origins = {str(r["forecast_origin_ist"]) for r in feat_rows}
    if len(forecast_runs) != 1 or len(origins) != 1:
        raise LiveInferenceError(
            f"Expected single forecast_run_id and origin in feature_run_id={selected_feature_run_id}, "
            f"got runs={sorted(forecast_runs)}, origins={sorted(origins)}"
        )
    selected_wx_run_id = next(iter(forecast_runs))
    selected_origin_str = next(iter(origins))

    generated_dt = parse_ist_timestamp(now_ist or datetime.now(tz=IST))
    generated_str = format_ist_timestamp(generated_dt)
    inference_run_id = uuid.uuid4().hex
    expected_unit = str(config.aq_source["expected_unit"])

    records_to_persist: list[tuple[Any, ...]] = []
    available_count = 0
    unavailable_count = 0

    for row in feat_rows:
        horizon = int(row["horizon_hours"])
        param = str(row["parameter_name"])
        route = route_map.get((horizon, param))
        if route is None:
            raise LiveInferenceError(f"No routing policy defined for ({horizon}h, {param}).")

        decision = _route_and_predict_row(row, route, loaded_artifacts)
        valid_dt = parse_ist_timestamp(row["valid_timestamp_ist"], assume_ist=False)

        # Contract validation via PredictionRecord
        pred_record = PredictionRecord(
            station_id=str(row["station_id"]),
            parameter_name=param,
            horizon_hours=horizon,
            valid_timestamp_ist=valid_dt,
            prediction_value=decision["prediction_value"],
            unit=expected_unit,
            model_id=decision["model_id"],
            model_version=decision["model_version"],
            source_weather_run_id=selected_wx_run_id,
            aq_roll_mean_168h_available=bool(row["aq_roll_mean_168h_available"]),
            fallback_used=decision["fallback_used"],
            generated_at_ist=generated_dt,
            reliability_tier=decision["reliability_tier"],
            reliability_reasons=decision["reliability_reasons"],
        )

        if decision["availability_status"] == "available":
            available_count += 1
        else:
            unavailable_count += 1

        pkey = f"{selected_origin_str}|{pred_record.station_id}|{pred_record.parameter_name}|{pred_record.horizon_hours}|{selected_wx_run_id}"
        records_to_persist.append(
            (
                pkey,
                inference_run_id,
                selected_feature_run_id,
                pred_record.station_id,
                pred_record.parameter_name,
                pred_record.horizon_hours,
                selected_origin_str,
                format_ist_timestamp(pred_record.valid_timestamp_ist),
                pred_record.prediction_value,
                pred_record.unit,
                pred_record.model_id,
                pred_record.model_version,
                decision["routing_decision"],
                pred_record.fallback_used,
                pred_record.source_weather_run_id,
                str(row["aq_freshness_status"]),
                pred_record.aq_roll_mean_168h_available,
                bool(row["aq_history_sufficient"]),
                str(row["missing_features_json"]),
                generated_str,
                decision["availability_status"],
                pred_record.reliability_tier,
                json.dumps(list(pred_record.reliability_reasons)),
                decision["shadow_model_id"],
                decision["shadow_prediction_value"],
            )
        )

    serving_db.parent.mkdir(parents=True, exist_ok=True)
    srv_conn = duckdb.connect(str(serving_db))
    rows_inserted = 0
    rows_updated = 0
    try:
        init_serving_db(srv_conn)
        srv_conn.execute("BEGIN TRANSACTION;")
        try:
            keys = [r[0] for r in records_to_persist]
            if keys:
                placeholders = ", ".join(["?"] * len(keys))
                existing = srv_conn.execute(
                    f"SELECT prediction_key FROM aq_predictions WHERE prediction_key IN ({placeholders});",
                    keys,
                ).fetchall()
                existing_keys = {r[0] for r in existing}
                rows_updated = len(existing_keys)
                rows_inserted = len(keys) - rows_updated

                srv_conn.executemany(
                    """
                    INSERT OR REPLACE INTO aq_predictions VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    );
                    """,
                    records_to_persist,
                )

            srv_conn.execute(
                """
                INSERT INTO inference_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                [
                    inference_run_id,
                    selected_feature_run_id,
                    selected_origin_str,
                    selected_wx_run_id,
                    generated_str,
                    len(records_to_persist),
                    available_count,
                    unavailable_count,
                    rows_inserted,
                    rows_updated,
                    "success",
                    None,
                ],
            )
            srv_conn.execute("COMMIT;")
        except Exception:
            srv_conn.execute("ROLLBACK;")
            raise
    finally:
        srv_conn.close()

    return InferenceRunResult(
        inference_run_id=inference_run_id,
        feature_run_id=selected_feature_run_id,
        forecast_origin_ist=selected_origin_str,
        forecast_run_id=selected_wx_run_id,
        generated_at_ist=generated_str,
        rows_evaluated=len(records_to_persist),
        available_predictions=available_count,
        unavailable_predictions=unavailable_count,
        rows_inserted=rows_inserted,
        rows_updated=rows_updated,
        status="success",
        notes=None,
    )


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run production AQ forecast inference over live_features.duckdb."
    )
    parser.add_argument("--feature-run-id", type=str, default=None)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    cfg = load_app_config(require_secrets=False, require_openaq_secret=False)
    logging.basicConfig(level=getattr(logging, cfg.logging["level"], logging.INFO))
    res = run_live_inference(cfg, feature_run_id=args.feature_run_id)
    print(
        json.dumps(
            {
                "inference_run_id": res.inference_run_id,
                "feature_run_id": res.feature_run_id,
                "forecast_origin_ist": res.forecast_origin_ist,
                "forecast_run_id": res.forecast_run_id,
                "generated_at_ist": res.generated_at_ist,
                "rows_evaluated": res.rows_evaluated,
                "available_predictions": res.available_predictions,
                "unavailable_predictions": res.unavailable_predictions,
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
