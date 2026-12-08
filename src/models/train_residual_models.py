from __future__ import annotations

import csv
import os
import time
from pathlib import Path
from typing import Any

import duckdb
import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

try:
    from src.features.build_aligned_dataset import atomic_duckdb_copy_parquet, atomic_write_json
    from src.features.build_features import LEAD_HOURS_LIST
    from src.models.evaluate_baselines import BASELINE_RESULTS_DIR, PROTOCOLS
    from src.models.model_utils import (
        FORBIDDEN_PREDICTOR_COLS,
        _to_float64_nan,
        build_feature_matrix,
        compute_regression_metrics,
        fit_station_mapping,
        load_declared_feature_cols,
        sha256_file,
    )
    from src.models.split_datasets import SPLITS_OUTPUT_DIR
    from src.models.train_models import (
        EXPERIMENT_DIR as ABS_EXPERIMENT_DIR,
        HGBR_HYPERPARAMS,
        POLLUTANTS,
        _atomic_write_csv,
        _load_best_val_baselines,
        _pollutant_slug,
    )
except ImportError:
    from pathlib import Path as _P
    import sys as _sys

    _ROOT = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(_ROOT / "features"))
    _sys.path.insert(0, str(_ROOT / "models"))
    from build_aligned_dataset import atomic_duckdb_copy_parquet, atomic_write_json
    from build_features import LEAD_HOURS_LIST
    from evaluate_baselines import BASELINE_RESULTS_DIR, PROTOCOLS
    from model_utils import (
        FORBIDDEN_PREDICTOR_COLS,
        _to_float64_nan,
        build_feature_matrix,
        compute_regression_metrics,
        fit_station_mapping,
        load_declared_feature_cols,
        sha256_file,
    )
    from split_datasets import SPLITS_OUTPUT_DIR
    from train_models import (
        EXPERIMENT_DIR as ABS_EXPERIMENT_DIR,
        HGBR_HYPERPARAMS,
        POLLUTANTS,
        _atomic_write_csv,
        _load_best_val_baselines,
        _pollutant_slug,
    )


RESIDUAL_EXPERIMENT_DIR = Path("data/processed/ml_experiments/hist_gradient_boosting_residual")
REFERENCE_COL = "aq_roll_mean_168h"
RESIDUAL_MODEL_NAME = "hist_gradient_boosting_residual"

RESIDUAL_VAL_METRIC_COLUMNS: tuple[str, ...] = (
    "eval_scope",
    "protocol",
    "split",
    "lead_hours_nominal",
    "station_id",
    "parameter_name",
    "model_name",
    "total_eligible_targets",
    "non_null_predictions",
    "coverage_pct",
    "negative_prediction_count",
    "mae",
    "rmse",
    "r2",
    "mean_bias",
    "abs_hgbr_rmse",
    "abs_hgbr_mae",
    "abs_hgbr_mean_bias",
    "rmse_diff_vs_abs_hgbr",
    "rmse_imp_pct_vs_abs_hgbr",
    "beats_abs_hgbr",
    "best_baseline_name",
    "best_baseline_rmse",
    "best_baseline_mae",
    "best_baseline_mean_bias",
    "rmse_diff_vs_best_baseline",
    "rmse_imp_pct_vs_best_baseline",
    "beats_best_baseline",
)


def load_residual_predictor_cols() -> list[str]:
    """Return the 38 declared feature columns excluding aq_roll_mean_168h."""
    all_cols = load_declared_feature_cols()
    predictor_cols = [c for c in all_cols if c != REFERENCE_COL]
    if REFERENCE_COL in predictor_cols:
        raise ValueError(f"{REFERENCE_COL} must not be in residual predictors.")
    forbidden = FORBIDDEN_PREDICTOR_COLS | {"residual_target", REFERENCE_COL}
    overlap = forbidden.intersection(predictor_cols)
    if overlap:
        raise ValueError(f"Forbidden columns in residual predictors: {sorted(overlap)}")
    if len(predictor_cols) != 38:
        raise ValueError(f"Expected 38 residual numeric predictors, got {len(predictor_cols)}")
    return predictor_cols


def reconstruct_predictions(
    predicted_residual: np.ndarray,
    roll_mean_168h: np.ndarray,
) -> np.ndarray:
    """Reconstruct AQ forecast as predicted_residual + aq_roll_mean_168h without clipping.

    Rows where aq_roll_mean_168h is NaN remain NaN.
    """
    out = predicted_residual.astype(np.float64) + roll_mean_168h.astype(np.float64)
    out[np.isnan(roll_mean_168h)] = np.nan
    return out


def fetch_residual_split_columns(
    con: duckdb.DuckDBPyConnection,
    parquet_path: Path,
    parameter_name: str,
    predictor_cols: list[str],
    require_eligible_and_ref: bool,
) -> dict[str, np.ndarray]:
    """Fetch metadata, target, reference aq_roll_mean_168h, QA, and 38 predictor columns."""
    meta_and_ref = [
        "weather_model",
        "station_id",
        "parameter_name",
        "valid_timestamp_ist",
        "origin_timestamp_nominal_ist",
        "lead_hours_nominal",
        "aq_value",
        REFERENCE_COL,
        "is_training_target_valid",
        "is_primary_training_eligible",
    ]
    select_cols = ", ".join(meta_and_ref + predictor_cols)
    where_clause = "WHERE parameter_name = ?"
    if require_eligible_and_ref:
        where_clause += (
            " AND is_training_target_valid = TRUE"
            " AND is_primary_training_eligible = TRUE"
            " AND aq_value IS NOT NULL"
            f" AND {REFERENCE_COL} IS NOT NULL"
        )
    sql = (
        f"SELECT {select_cols} "
        f"FROM read_parquet('{parquet_path.as_posix()}') "
        f"{where_clause} "
        "ORDER BY station_id, valid_timestamp_ist"
    )
    return con.execute(sql, [parameter_name]).fetchnumpy()


def _extended_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict[str, Any]:
    m = compute_regression_metrics(y_true, y_pred)
    valid = (~np.isnan(y_true)) & (~np.isnan(y_pred))
    if int(np.sum(valid)) == 0:
        m["mean_bias"] = None
        m["negative_prediction_count"] = 0
    else:
        m["mean_bias"] = round(float(np.mean(y_pred[valid] - y_true[valid])), 6)
        m["negative_prediction_count"] = int(np.sum(y_pred[valid] < 0.0))
    return m


def _compare_pair(ml_rmse: float | None, ref_rmse: float | None) -> tuple[float | None, float | None, bool | None]:
    if ml_rmse is None or ref_rmse is None:
        return None, None, None
    diff = round(ml_rmse - ref_rmse, 6)
    imp_pct = round(100.0 * (ref_rmse - ml_rmse) / ref_rmse, 4) if ref_rmse > 0 else None
    return diff, imp_pct, (ml_rmse < ref_rmse)


def train_and_validate_residual_single(
    con: duckdb.DuckDBPyConnection,
    protocol: str,
    lead_hours: int,
    parameter_name: str,
    predictor_cols: list[str],
    splits_dir: Path,
    model_out_path: Path,
) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """Train one residual-target HGBR model on eligible non-null-ref train rows and predict val."""
    train_pq = splits_dir / protocol / f"lead_{lead_hours}h" / "train.parquet"
    val_pq = splits_dir / protocol / f"lead_{lead_hours}h" / "val.parquet"

    total_train_eligible = int(
        con.execute(
            f"""
            SELECT COUNT(*) FROM read_parquet('{train_pq.as_posix()}')
            WHERE parameter_name = ?
              AND is_training_target_valid = TRUE
              AND is_primary_training_eligible = TRUE
              AND aq_value IS NOT NULL
            """,
            [parameter_name],
        ).fetchone()[0]
    )

    train_data = fetch_residual_split_columns(
        con, train_pq, parameter_name, predictor_cols, require_eligible_and_ref=True
    )
    station_mapping = fit_station_mapping(train_data["station_id"].tolist())
    X_train, station_col_idx = build_feature_matrix(train_data, predictor_cols, station_mapping)
    y_train_abs = _to_float64_nan(train_data["aq_value"])
    ref_train = _to_float64_nan(train_data[REFERENCE_COL])
    y_train_res = y_train_abs - ref_train

    t0 = time.perf_counter()
    model = HistGradientBoostingRegressor(
        **HGBR_HYPERPARAMS,
        categorical_features=[station_col_idx],
    )
    model.fit(X_train, y_train_res)
    train_sec = round(time.perf_counter() - t0, 3)

    model_out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_model = model_out_path.with_suffix(".joblib.tmp")
    joblib.dump(
        {
            "model": model,
            "target_definition": f"aq_value - {REFERENCE_COL}",
            "reconstruction_rule": f"predicted_residual + {REFERENCE_COL}",
            "station_mapping": station_mapping,
            "feature_cols": predictor_cols,
            "excluded_reference_col": REFERENCE_COL,
            "categorical_feature_indices": [station_col_idx],
            "protocol": protocol,
            "lead_hours_nominal": lead_hours,
            "parameter_name": parameter_name,
            "hyperparams": HGBR_HYPERPARAMS,
        },
        tmp_model,
    )
    os.replace(tmp_model, model_out_path)

    val_data = fetch_residual_split_columns(
        con, val_pq, parameter_name, predictor_cols, require_eligible_and_ref=False
    )
    X_val, _ = build_feature_matrix(val_data, predictor_cols, station_mapping)
    y_val_abs = _to_float64_nan(val_data["aq_value"])
    ref_val = _to_float64_nan(val_data[REFERENCE_COL])
    res_target_val = y_val_abs - ref_val
    pred_res = model.predict(X_val).astype(np.float64)
    final_pred = reconstruct_predictions(pred_res, ref_val)

    val_out = {
        "weather_model": val_data["weather_model"],
        "station_id": val_data["station_id"],
        "parameter_name": val_data["parameter_name"],
        "valid_timestamp_ist": val_data["valid_timestamp_ist"],
        "origin_timestamp_nominal_ist": val_data["origin_timestamp_nominal_ist"],
        "lead_hours_nominal": val_data["lead_hours_nominal"],
        "aq_value": y_val_abs,
        REFERENCE_COL: ref_val,
        "residual_target": res_target_val,
        "predicted_residual": pred_res,
        "prediction": final_pred,
        "is_training_target_valid": val_data["is_training_target_valid"],
        "is_primary_training_eligible": val_data["is_primary_training_eligible"],
    }

    val_elig_mask = (val_data["is_training_target_valid"] == True) & (
        val_data["is_primary_training_eligible"] == True
    )
    model_info = {
        "protocol": protocol,
        "lead_hours_nominal": lead_hours,
        "parameter_name": parameter_name,
        "model_path": model_out_path.as_posix(),
        "model_sha256": sha256_file(model_out_path),
        "station_encoding": station_mapping,
        "train_eligible_total_rows": total_train_eligible,
        "train_used_rows": int(len(y_train_res)),
        "train_excluded_null_ref_rows": int(total_train_eligible - len(y_train_res)),
        "val_total_rows": int(len(final_pred)),
        "val_eligible_rows": int(np.sum(val_elig_mask)),
        "val_eligible_non_null_ref_rows": int(np.sum(val_elig_mask & (~np.isnan(ref_val)))),
        "training_duration_sec": train_sec,
    }
    return model_info, val_out


def _build_metric_row(
    eval_scope: str,
    protocol: str,
    lead_hours: int,
    station_id: str,
    parameter_name: str,
    y_true: np.ndarray,
    y_res_pred: np.ndarray,
    y_abs_pred: np.ndarray | None = None,
    best_base_name: str | None = None,
    y_base_pred: np.ndarray | None = None,
) -> dict[str, Any]:
    res_m = _extended_metrics(y_true, y_res_pred)
    abs_m = _extended_metrics(y_true, y_abs_pred) if y_abs_pred is not None else None
    base_m = _extended_metrics(y_true, y_base_pred) if y_base_pred is not None else None

    abs_diff, abs_imp, beats_abs = _compare_pair(res_m["rmse"], abs_m["rmse"] if abs_m else None)
    base_diff, base_imp, beats_base = _compare_pair(res_m["rmse"], base_m["rmse"] if base_m else None)

    return {
        "eval_scope": eval_scope,
        "protocol": protocol,
        "split": "val",
        "lead_hours_nominal": lead_hours,
        "station_id": station_id,
        "parameter_name": parameter_name,
        "model_name": RESIDUAL_MODEL_NAME,
        **res_m,
        "abs_hgbr_rmse": abs_m["rmse"] if abs_m else None,
        "abs_hgbr_mae": abs_m["mae"] if abs_m else None,
        "abs_hgbr_mean_bias": abs_m["mean_bias"] if abs_m else None,
        "rmse_diff_vs_abs_hgbr": abs_diff,
        "rmse_imp_pct_vs_abs_hgbr": abs_imp,
        "beats_abs_hgbr": beats_abs,
        "best_baseline_name": best_base_name,
        "best_baseline_rmse": base_m["rmse"] if base_m else None,
        "best_baseline_mae": base_m["mae"] if base_m else None,
        "best_baseline_mean_bias": base_m["mean_bias"] if base_m else None,
        "rmse_diff_vs_best_baseline": base_diff,
        "rmse_imp_pct_vs_best_baseline": base_imp,
        "beats_best_baseline": beats_base,
    }


def run_residual_hgbr_experiment(
    splits_dir: Path = SPLITS_OUTPUT_DIR,
    output_dir: Path = RESIDUAL_EXPERIMENT_DIR,
    abs_experiment_dir: Path = ABS_EXPERIMENT_DIR,
    baseline_results_dir: Path = BASELINE_RESULTS_DIR,
) -> dict[str, Any]:
    """Train 12 residual-target HGBR models and evaluate strictly on validation splits."""
    predictor_cols = load_residual_predictor_cols()
    best_baselines = _load_best_val_baselines(baseline_results_dir / "baseline_metrics.csv")

    con = duckdb.connect()
    try:
        total_t0 = time.perf_counter()
        model_records: list[dict[str, Any]] = []
        val_pred_files: list[dict[str, Any]] = []
        val_metrics_rows: list[dict[str, Any]] = []

        for protocol in PROTOCOLS:
            for h in LEAD_HOURS_LIST:
                combined_chunks: list[dict[str, np.ndarray]] = []
                for param in POLLUTANTS:
                    slug = _pollutant_slug(param)
                    model_path = (
                        output_dir / "models" / protocol / f"lead_{h}h" / f"{slug}_hgbr_residual.joblib"
                    )
                    m_info, val_out = train_and_validate_residual_single(
                        con=con,
                        protocol=protocol,
                        lead_hours=h,
                        parameter_name=param,
                        predictor_cols=predictor_cols,
                        splits_dir=splits_dir,
                        model_out_path=model_path,
                    )
                    model_records.append(m_info)
                    combined_chunks.append(val_out)

                merged = {
                    k: np.concatenate([chunk[k] for chunk in combined_chunks])
                    for k in combined_chunks[0]
                }
                con.register("_res_val_reg", merged)
                val_pq_out = (
                    output_dir / "predictions" / protocol / f"lead_{h}h" / "val_predictions.parquet"
                )
                pred_sql = f"""
                    SELECT
                        '{protocol}' AS protocol,
                        'val' AS split,
                        weather_model,
                        '{RESIDUAL_MODEL_NAME}' AS model_name,
                        station_id,
                        parameter_name,
                        valid_timestamp_ist,
                        origin_timestamp_nominal_ist,
                        lead_hours_nominal,
                        aq_value,
                        {REFERENCE_COL},
                        residual_target,
                        predicted_residual,
                        prediction,
                        is_training_target_valid,
                        is_primary_training_eligible
                    FROM _res_val_reg
                    ORDER BY station_id, parameter_name, valid_timestamp_ist
                """
                val_sha = atomic_duckdb_copy_parquet(con, pred_sql, val_pq_out)
                con.unregister("_res_val_reg")
                val_pred_files.append(
                    {
                        "protocol": protocol,
                        "lead_hours_nominal": h,
                        "split": "val",
                        "output_path": val_pq_out.as_posix(),
                        "sha256": val_sha,
                        "total_rows": int(len(merged["prediction"])),
                    }
                )

                # Load aligned val predictions for residual HGBR, absolute HGBR, and baselines
                abs_pq = abs_experiment_dir / "predictions" / protocol / f"lead_{h}h" / "val_predictions.parquet"
                base_pq = baseline_results_dir / "predictions" / protocol / f"lead_{h}h" / "val_predictions.parquet"

                joined = con.execute(
                    f"""
                    SELECT
                        r.station_id,
                        r.parameter_name,
                        r.aq_value,
                        r.prediction AS res_pred,
                        a.prediction AS abs_pred,
                        b1.prediction AS pers_pred,
                        b2.prediction AS r168_pred,
                        b3.prediction AS clim_pred
                    FROM read_parquet('{val_pq_out.as_posix()}') r
                    JOIN read_parquet('{abs_pq.as_posix()}') a
                      USING (station_id, parameter_name, valid_timestamp_ist)
                    LEFT JOIN read_parquet('{base_pq.as_posix()}') b1
                      ON r.station_id = b1.station_id AND r.parameter_name = b1.parameter_name
                     AND r.valid_timestamp_ist = b1.valid_timestamp_ist AND b1.baseline_name = 'origin_persistence'
                    LEFT JOIN read_parquet('{base_pq.as_posix()}') b2
                      ON r.station_id = b2.station_id AND r.parameter_name = b2.parameter_name
                     AND r.valid_timestamp_ist = b2.valid_timestamp_ist AND b2.baseline_name = 'rolling_mean_168h'
                    LEFT JOIN read_parquet('{base_pq.as_posix()}') b3
                      ON r.station_id = b3.station_id AND r.parameter_name = b3.parameter_name
                     AND r.valid_timestamp_ist = b3.valid_timestamp_ist AND b3.baseline_name = 'seasonal_diurnal_climatology'
                    WHERE r.is_training_target_valid = TRUE
                      AND r.is_primary_training_eligible = TRUE
                      AND r.aq_value IS NOT NULL
                    ORDER BY r.station_id, r.parameter_name, r.valid_timestamp_ist
                    """
                ).fetchnumpy()

                st_arr = joined["station_id"]
                pm_arr = joined["parameter_name"]
                y_true = _to_float64_nan(joined["aq_value"])
                y_res = _to_float64_nan(joined["res_pred"])
                y_abs = _to_float64_nan(joined["abs_pred"])
                base_map = {
                    "origin_persistence": _to_float64_nan(joined["pers_pred"]),
                    "rolling_mean_168h": _to_float64_nan(joined["r168_pred"]),
                    "seasonal_diurnal_climatology": _to_float64_nan(joined["clim_pred"]),
                }

                for param in POLLUTANTS:
                    pm_mask = pm_arr == param
                    # Station-level full_eligible & matched_subset
                    for st in sorted({str(s) for s in st_arr[pm_mask]}):
                        st_mask = pm_mask & (st_arr == st)
                        b_info = best_baselines.get((protocol, h, st, param))
                        b_name = b_info["baseline_name"] if b_info else None
                        y_base = base_map.get(b_name) if b_name else None

                        val_metrics_rows.append(
                            _build_metric_row(
                                "full_eligible", protocol, h, st, param,
                                y_true[st_mask], y_res[st_mask], y_abs[st_mask],
                                b_name, y_base[st_mask] if y_base is not None else None,
                            )
                        )
                        match_mask = st_mask & (~np.isnan(y_res)) & (~np.isnan(y_abs))
                        if y_base is not None:
                            match_mask = match_mask & (~np.isnan(y_base))
                        val_metrics_rows.append(
                            _build_metric_row(
                                "matched_subset", protocol, h, st, param,
                                y_true[match_mask], y_res[match_mask], y_abs[match_mask],
                                b_name, y_base[match_mask] if y_base is not None else None,
                            )
                        )

                    # ALL aggregate full_eligible & matched_subset (vs abs HGBR)
                    val_metrics_rows.append(
                        _build_metric_row(
                            "full_eligible", protocol, h, "ALL", param,
                            y_true[pm_mask], y_res[pm_mask], y_abs[pm_mask],
                        )
                    )
                    agg_match = pm_mask & (~np.isnan(y_res)) & (~np.isnan(y_abs))
                    val_metrics_rows.append(
                        _build_metric_row(
                            "matched_subset", protocol, h, "ALL", param,
                            y_true[agg_match], y_res[agg_match], y_abs[agg_match],
                        )
                    )

        val_metrics_csv = output_dir / "val_metrics.csv"
        _atomic_write_csv(val_metrics_csv, RESIDUAL_VAL_METRIC_COLUMNS, val_metrics_rows)

        matched_station = [
            r for r in val_metrics_rows if r["eval_scope"] == "matched_subset" and r["station_id"] != "ALL"
        ]
        manifest: dict[str, Any] = {
            "model_name": RESIDUAL_MODEL_NAME,
            "target_definition": f"aq_value - {REFERENCE_COL}",
            "reconstruction_rule": f"predicted_residual + {REFERENCE_COL} (NULL preserved when reference is NULL; no clipping)",
            "hyperparams": HGBR_HYPERPARAMS,
            "feature_cols": predictor_cols,
            "excluded_reference_col": REFERENCE_COL,
            "categorical_predictors": ["station_id"],
            "categorical_feature_indices": [len(predictor_cols)],
            "evaluation_split": "val_only",
            "test_split_accessed": False,
            "total_training_duration_sec": round(time.perf_counter() - total_t0, 3),
            "val_metrics_csv": val_metrics_csv.as_posix(),
            "val_metrics_csv_sha256": sha256_file(val_metrics_csv),
            "models": model_records,
            "validation_prediction_files": val_pred_files,
            "matched_subset_summary": {
                "total_station_groups": len(matched_station),
                "beats_abs_hgbr_count": sum(1 for r in matched_station if r["beats_abs_hgbr"] is True),
                "beats_best_baseline_count": sum(1 for r in matched_station if r["beats_best_baseline"] is True),
                "total_negative_predictions_full_val": sum(
                    r["negative_prediction_count"]
                    for r in val_metrics_rows
                    if r["eval_scope"] == "full_eligible" and r["station_id"] == "ALL"
                ),
            },
        }
        atomic_write_json(output_dir / "experiment_manifest.json", manifest)
        return manifest
    finally:
        con.close()


if __name__ == "__main__":
    m = run_residual_hgbr_experiment()
    s = m["matched_subset_summary"]
    print(
        f"Trained {len(m['models'])} residual models in {m['total_training_duration_sec']}s | "
        f"Matched beats abs HGBR: {s['beats_abs_hgbr_count']}/{s['total_station_groups']} | "
        f"Matched beats best baseline: {s['beats_best_baseline_count']}/{s['total_station_groups']} | "
        f"Negative val predictions: {s['total_negative_predictions_full_val']}"
    )
