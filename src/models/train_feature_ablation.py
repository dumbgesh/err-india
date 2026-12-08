from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import duckdb
import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

try:
    from src.features.air_quality import AQ_FEATURE_COLS
    from src.features.build_aligned_dataset import atomic_duckdb_copy_parquet, atomic_write_json
    from src.features.build_features import LEAD_HOURS_LIST
    from src.features.temporal import TEMPORAL_FEATURE_COLS
    from src.features.weather import WEATHER_FEATURE_COLS
    from src.models.evaluate_baselines import BASELINE_RESULTS_DIR, PROTOCOLS
    from src.models.model_utils import (
        FORBIDDEN_PREDICTOR_COLS,
        _to_float64_nan,
        build_feature_matrix,
        fit_station_mapping,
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
    from src.models.train_residual_models import (
        REFERENCE_COL,
        RESIDUAL_EXPERIMENT_DIR,
        _compare_pair,
        _extended_metrics,
        fetch_residual_split_columns,
        load_residual_predictor_cols,
        reconstruct_predictions,
    )
except ImportError:
    from pathlib import Path as _P
    import sys as _sys

    _ROOT = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(_ROOT / "features"))
    _sys.path.insert(0, str(_ROOT / "models"))
    from air_quality import AQ_FEATURE_COLS
    from build_aligned_dataset import atomic_duckdb_copy_parquet, atomic_write_json
    from build_features import LEAD_HOURS_LIST
    from temporal import TEMPORAL_FEATURE_COLS
    from weather import WEATHER_FEATURE_COLS
    from evaluate_baselines import BASELINE_RESULTS_DIR, PROTOCOLS
    from model_utils import (
        FORBIDDEN_PREDICTOR_COLS,
        _to_float64_nan,
        build_feature_matrix,
        fit_station_mapping,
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
    from train_residual_models import (
        REFERENCE_COL,
        RESIDUAL_EXPERIMENT_DIR,
        _compare_pair,
        _extended_metrics,
        fetch_residual_split_columns,
        load_residual_predictor_cols,
        reconstruct_predictions,
    )


ABLATION_EXPERIMENT_DIR = Path("data/processed/ml_experiments/hist_gradient_boosting_residual_ablation")

AQ_PREDICTOR_COLS: list[str] = [c for c in AQ_FEATURE_COLS if c != REFERENCE_COL]
WEATHER_PREDICTOR_COLS: list[str] = list(WEATHER_FEATURE_COLS)
TEMPORAL_PREDICTOR_COLS: list[str] = list(TEMPORAL_FEATURE_COLS)

ABLATION_ARMS: dict[str, list[str]] = {
    "aq_only": list(AQ_PREDICTOR_COLS),
    "weather_only": list(WEATHER_PREDICTOR_COLS),
    "temporal_only": list(TEMPORAL_PREDICTOR_COLS),
    "aq_weather": list(AQ_PREDICTOR_COLS) + list(WEATHER_PREDICTOR_COLS),
    "aq_temporal": list(AQ_PREDICTOR_COLS) + list(TEMPORAL_PREDICTOR_COLS),
    "weather_temporal": list(WEATHER_PREDICTOR_COLS) + list(TEMPORAL_PREDICTOR_COLS),
}

ABLATION_METRIC_COLUMNS: tuple[str, ...] = (
    "variant",
    "eval_scope",
    "protocol",
    "split",
    "lead_hours_nominal",
    "station_id",
    "parameter_name",
    "num_numeric_predictors",
    "total_eligible_targets",
    "non_null_predictions",
    "coverage_pct",
    "negative_prediction_count",
    "mae",
    "rmse",
    "r2",
    "mean_bias",
    "all_features_res_rmse",
    "all_features_res_mae",
    "all_features_res_mean_bias",
    "rmse_diff_vs_all_features",
    "rmse_imp_pct_vs_all_features",
    "beats_all_features",
    "abs_hgbr_rmse",
    "rmse_diff_vs_abs_hgbr",
    "rmse_imp_pct_vs_abs_hgbr",
    "beats_abs_hgbr",
    "best_baseline_name",
    "best_baseline_rmse",
    "rmse_diff_vs_best_baseline",
    "rmse_imp_pct_vs_best_baseline",
    "beats_best_baseline",
)


def validate_ablation_feature_groups() -> None:
    """Assert disjointness, completeness (38 predictors), and leakage-guard compliance."""
    s_aq = set(AQ_PREDICTOR_COLS)
    s_wx = set(WEATHER_PREDICTOR_COLS)
    s_tm = set(TEMPORAL_PREDICTOR_COLS)
    if s_aq & s_wx or s_aq & s_tm or s_wx & s_tm:
        raise ValueError("Feature groups must be pairwise disjoint.")
    union = s_aq | s_wx | s_tm
    declared = set(load_residual_predictor_cols())
    if union != declared:
        raise ValueError(f"Feature group union mismatch: diff={union ^ declared}")
    forbidden = FORBIDDEN_PREDICTOR_COLS | {"residual_target", REFERENCE_COL}
    for arm_name, cols in ABLATION_ARMS.items():
        if forbidden.intersection(cols):
            raise ValueError(f"Forbidden column in arm {arm_name}: {forbidden.intersection(cols)}")


def _build_ablation_row(
    variant: str,
    eval_scope: str,
    protocol: str,
    lead_hours: int,
    station_id: str,
    parameter_name: str,
    num_numeric_predictors: int,
    y_true: np.ndarray,
    y_var: np.ndarray,
    y_all_res: np.ndarray,
    y_abs: np.ndarray,
    best_base_name: str | None = None,
    y_base: np.ndarray | None = None,
) -> dict[str, Any]:
    vm = _extended_metrics(y_true, y_var)
    rm = _extended_metrics(y_true, y_all_res)
    am = _extended_metrics(y_true, y_abs)
    bm = _extended_metrics(y_true, y_base) if y_base is not None else None

    r_diff, r_imp, r_beats = _compare_pair(vm["rmse"], rm["rmse"])
    a_diff, a_imp, a_beats = _compare_pair(vm["rmse"], am["rmse"])
    b_diff, b_imp, b_beats = _compare_pair(vm["rmse"], bm["rmse"] if bm else None)

    return {
        "variant": variant,
        "eval_scope": eval_scope,
        "protocol": protocol,
        "split": "val",
        "lead_hours_nominal": lead_hours,
        "station_id": station_id,
        "parameter_name": parameter_name,
        "num_numeric_predictors": num_numeric_predictors,
        **vm,
        "all_features_res_rmse": rm["rmse"],
        "all_features_res_mae": rm["mae"],
        "all_features_res_mean_bias": rm["mean_bias"],
        "rmse_diff_vs_all_features": r_diff,
        "rmse_imp_pct_vs_all_features": r_imp,
        "beats_all_features": r_beats,
        "abs_hgbr_rmse": am["rmse"],
        "rmse_diff_vs_abs_hgbr": a_diff,
        "rmse_imp_pct_vs_abs_hgbr": a_imp,
        "beats_abs_hgbr": a_beats,
        "best_baseline_name": best_base_name,
        "best_baseline_rmse": bm["rmse"] if bm else None,
        "rmse_diff_vs_best_baseline": b_diff,
        "rmse_imp_pct_vs_best_baseline": b_imp,
        "beats_best_baseline": b_beats,
    }


def run_feature_ablation_experiment(
    splits_dir: Path = SPLITS_OUTPUT_DIR,
    output_dir: Path = ABLATION_EXPERIMENT_DIR,
    ctrl_res_dir: Path = RESIDUAL_EXPERIMENT_DIR,
    abs_dir: Path = ABS_EXPERIMENT_DIR,
    baseline_results_dir: Path = BASELINE_RESULTS_DIR,
) -> dict[str, Any]:
    """Train 72 residual HGBR ablation models and compare on matched validation rows."""
    validate_ablation_feature_groups()
    best_baselines = _load_best_val_baselines(baseline_results_dir / "baseline_metrics.csv")

    con = duckdb.connect()
    try:
        total_t0 = time.perf_counter()
        model_records: list[dict[str, Any]] = []
        val_pred_files: list[dict[str, Any]] = []
        val_metrics_rows: list[dict[str, Any]] = []

        for arm_name, arm_cols in ABLATION_ARMS.items():
            for protocol in PROTOCOLS:
                for h in LEAD_HOURS_LIST:
                    train_pq = splits_dir / protocol / f"lead_{h}h" / "train.parquet"
                    val_pq = splits_dir / protocol / f"lead_{h}h" / "val.parquet"
                    combined_chunks: list[dict[str, np.ndarray]] = []

                    for param in POLLUTANTS:
                        train_data = fetch_residual_split_columns(
                            con, train_pq, param, arm_cols, require_eligible_and_ref=True
                        )
                        station_mapping = fit_station_mapping(train_data["station_id"].tolist())
                        X_train, station_col_idx = build_feature_matrix(
                            train_data, arm_cols, station_mapping
                        )
                        y_train_res = _to_float64_nan(train_data["aq_value"]) - _to_float64_nan(
                            train_data[REFERENCE_COL]
                        )

                        t0 = time.perf_counter()
                        model = HistGradientBoostingRegressor(
                            **HGBR_HYPERPARAMS,
                            categorical_features=[station_col_idx],
                        )
                        model.fit(X_train, y_train_res)
                        train_sec = round(time.perf_counter() - t0, 3)

                        slug = _pollutant_slug(param)
                        model_path = (
                            output_dir / "models" / arm_name / protocol / f"lead_{h}h" / f"{slug}_hgbr.joblib"
                        )
                        model_path.parent.mkdir(parents=True, exist_ok=True)
                        tmp_model = model_path.with_suffix(".joblib.tmp")
                        joblib.dump(
                            {
                                "model": model,
                                "variant": arm_name,
                                "station_mapping": station_mapping,
                                "feature_cols": arm_cols,
                                "excluded_reference_col": REFERENCE_COL,
                                "categorical_feature_indices": [station_col_idx],
                                "protocol": protocol,
                                "lead_hours_nominal": h,
                                "parameter_name": param,
                                "hyperparams": HGBR_HYPERPARAMS,
                            },
                            tmp_model,
                        )
                        os.replace(tmp_model, model_path)

                        model_records.append(
                            {
                                "variant": arm_name,
                                "protocol": protocol,
                                "lead_hours_nominal": h,
                                "parameter_name": param,
                                "num_numeric_predictors": len(arm_cols),
                                "categorical_feature_indices": [station_col_idx],
                                "model_path": model_path.as_posix(),
                                "model_sha256": sha256_file(model_path),
                                "station_encoding": station_mapping,
                                "train_used_rows": int(len(y_train_res)),
                                "training_duration_sec": train_sec,
                            }
                        )

                        val_data = fetch_residual_split_columns(
                            con, val_pq, param, arm_cols, require_eligible_and_ref=False
                        )
                        X_val, _ = build_feature_matrix(val_data, arm_cols, station_mapping)
                        y_val_abs = _to_float64_nan(val_data["aq_value"])
                        ref_val = _to_float64_nan(val_data[REFERENCE_COL])
                        pred_res = model.predict(X_val).astype(np.float64)
                        final_pred = reconstruct_predictions(pred_res, ref_val)

                        combined_chunks.append(
                            {
                                "weather_model": val_data["weather_model"],
                                "station_id": val_data["station_id"],
                                "parameter_name": val_data["parameter_name"],
                                "valid_timestamp_ist": val_data["valid_timestamp_ist"],
                                "origin_timestamp_nominal_ist": val_data["origin_timestamp_nominal_ist"],
                                "lead_hours_nominal": val_data["lead_hours_nominal"],
                                "aq_value": y_val_abs,
                                REFERENCE_COL: ref_val,
                                "residual_target": y_val_abs - ref_val,
                                "predicted_residual": pred_res,
                                "prediction": final_pred,
                                "is_training_target_valid": val_data["is_training_target_valid"],
                                "is_primary_training_eligible": val_data["is_primary_training_eligible"],
                            }
                        )

                    merged = {
                        k: np.concatenate([chunk[k] for chunk in combined_chunks])
                        for k in combined_chunks[0]
                    }
                    con.register("_abl_val_reg", merged)
                    val_pq_out = (
                        output_dir / "predictions" / arm_name / protocol / f"lead_{h}h" / "val_predictions.parquet"
                    )
                    pred_sql = f"""
                        SELECT
                            '{arm_name}' AS variant,
                            '{protocol}' AS protocol,
                            'val' AS split,
                            weather_model,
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
                        FROM _abl_val_reg
                        ORDER BY station_id, parameter_name, valid_timestamp_ist
                    """
                    val_sha = atomic_duckdb_copy_parquet(con, pred_sql, val_pq_out)
                    con.unregister("_abl_val_reg")
                    val_pred_files.append(
                        {
                            "variant": arm_name,
                            "protocol": protocol,
                            "lead_hours_nominal": h,
                            "split": "val",
                            "output_path": val_pq_out.as_posix(),
                            "sha256": val_sha,
                            "total_rows": int(len(merged["prediction"])),
                        }
                    )

                    ctrl_pq = ctrl_res_dir / "predictions" / protocol / f"lead_{h}h" / "val_predictions.parquet"
                    abs_pq = abs_dir / "predictions" / protocol / f"lead_{h}h" / "val_predictions.parquet"
                    base_pq = baseline_results_dir / "predictions" / protocol / f"lead_{h}h" / "val_predictions.parquet"

                    joined = con.execute(
                        f"""
                        SELECT
                            v.station_id,
                            v.parameter_name,
                            v.aq_value,
                            v.prediction AS var_pred,
                            c.prediction AS ctrl_pred,
                            a.prediction AS abs_pred,
                            b1.prediction AS pers_pred,
                            b2.prediction AS r168_pred,
                            b3.prediction AS clim_pred
                        FROM read_parquet('{val_pq_out.as_posix()}') v
                        JOIN read_parquet('{ctrl_pq.as_posix()}') c
                          USING (station_id, parameter_name, valid_timestamp_ist)
                        JOIN read_parquet('{abs_pq.as_posix()}') a
                          USING (station_id, parameter_name, valid_timestamp_ist)
                        LEFT JOIN read_parquet('{base_pq.as_posix()}') b1
                          ON v.station_id = b1.station_id AND v.parameter_name = b1.parameter_name
                         AND v.valid_timestamp_ist = b1.valid_timestamp_ist AND b1.baseline_name = 'origin_persistence'
                        LEFT JOIN read_parquet('{base_pq.as_posix()}') b2
                          ON v.station_id = b2.station_id AND v.parameter_name = b2.parameter_name
                         AND v.valid_timestamp_ist = b2.valid_timestamp_ist AND b2.baseline_name = 'rolling_mean_168h'
                        LEFT JOIN read_parquet('{base_pq.as_posix()}') b3
                          ON v.station_id = b3.station_id AND v.parameter_name = b3.parameter_name
                         AND v.valid_timestamp_ist = b3.valid_timestamp_ist AND b3.baseline_name = 'seasonal_diurnal_climatology'
                        WHERE v.is_training_target_valid = TRUE
                          AND v.is_primary_training_eligible = TRUE
                          AND v.aq_value IS NOT NULL
                        ORDER BY v.station_id, v.parameter_name, v.valid_timestamp_ist
                        """
                    ).fetchnumpy()

                    st_arr = joined["station_id"]
                    pm_arr = joined["parameter_name"]
                    y_true = _to_float64_nan(joined["aq_value"])
                    y_var = _to_float64_nan(joined["var_pred"])
                    y_ctrl = _to_float64_nan(joined["ctrl_pred"])
                    y_abs = _to_float64_nan(joined["abs_pred"])
                    base_map = {
                        "origin_persistence": _to_float64_nan(joined["pers_pred"]),
                        "rolling_mean_168h": _to_float64_nan(joined["r168_pred"]),
                        "seasonal_diurnal_climatology": _to_float64_nan(joined["clim_pred"]),
                    }

                    for param in POLLUTANTS:
                        pm_mask = pm_arr == param
                        for st in sorted({str(s) for s in st_arr[pm_mask]}):
                            st_mask = pm_mask & (st_arr == st)
                            b_info = best_baselines.get((protocol, h, st, param))
                            b_name = b_info["baseline_name"] if b_info else None
                            y_base = base_map.get(b_name) if b_name else None

                            val_metrics_rows.append(
                                _build_ablation_row(
                                    arm_name, "full_eligible", protocol, h, st, param, len(arm_cols),
                                    y_true[st_mask], y_var[st_mask], y_ctrl[st_mask], y_abs[st_mask],
                                    b_name, y_base[st_mask] if y_base is not None else None,
                                )
                            )
                            match_mask = st_mask & (~np.isnan(y_var)) & (~np.isnan(y_ctrl)) & (~np.isnan(y_abs))
                            if y_base is not None:
                                match_mask = match_mask & (~np.isnan(y_base))
                            val_metrics_rows.append(
                                _build_ablation_row(
                                    arm_name, "matched_subset", protocol, h, st, param, len(arm_cols),
                                    y_true[match_mask], y_var[match_mask], y_ctrl[match_mask], y_abs[match_mask],
                                    b_name, y_base[match_mask] if y_base is not None else None,
                                )
                            )

                        val_metrics_rows.append(
                            _build_ablation_row(
                                arm_name, "full_eligible", protocol, h, "ALL", param, len(arm_cols),
                                y_true[pm_mask], y_var[pm_mask], y_ctrl[pm_mask], y_abs[pm_mask],
                            )
                        )
                        agg_match = pm_mask & (~np.isnan(y_var)) & (~np.isnan(y_ctrl)) & (~np.isnan(y_abs))
                        val_metrics_rows.append(
                            _build_ablation_row(
                                arm_name, "matched_subset", protocol, h, "ALL", param, len(arm_cols),
                                y_true[agg_match], y_var[agg_match], y_ctrl[agg_match], y_abs[agg_match],
                            )
                        )

        val_metrics_csv = output_dir / "val_metrics.csv"
        _atomic_write_csv(val_metrics_csv, ABLATION_METRIC_COLUMNS, val_metrics_rows)

        summary_by_arm: dict[str, Any] = {}
        for arm_name in ABLATION_ARMS:
            m_rows = [
                r
                for r in val_metrics_rows
                if r["variant"] == arm_name and r["eval_scope"] == "matched_subset" and r["station_id"] != "ALL"
            ]
            summary_by_arm[arm_name] = {
                "station_groups": len(m_rows),
                "beats_all_features_count": sum(1 for r in m_rows if r["beats_all_features"] is True),
                "beats_abs_hgbr_count": sum(1 for r in m_rows if r["beats_abs_hgbr"] is True),
                "beats_best_baseline_count": sum(1 for r in m_rows if r["beats_best_baseline"] is True),
            }

        manifest: dict[str, Any] = {
            "ablation_arms": {k: {"num_numeric_predictors": len(v), "categorical_feature_indices": [len(v)], "feature_cols": v} for k, v in ABLATION_ARMS.items()},
            "control_arm": "all_features (reused from hist_gradient_boosting_residual)",
            "hyperparams": HGBR_HYPERPARAMS,
            "excluded_reference_col": REFERENCE_COL,
            "categorical_predictors": ["station_id"],
            "evaluation_split": "val_only",
            "test_split_accessed": False,
            "total_training_duration_sec": round(time.perf_counter() - total_t0, 3),
            "val_metrics_csv": val_metrics_csv.as_posix(),
            "val_metrics_csv_sha256": sha256_file(val_metrics_csv),
            "models": model_records,
            "validation_prediction_files": val_pred_files,
            "summary_by_arm": summary_by_arm,
        }
        atomic_write_json(output_dir / "experiment_manifest.json", manifest)
        return manifest
    finally:
        con.close()


if __name__ == "__main__":
    m = run_feature_ablation_experiment()
    print(f"Trained {len(m['models'])} ablation models in {m['total_training_duration_sec']}s.")
    for arm, s in m["summary_by_arm"].items():
        print(
            f"  {arm:16s} | beats all_feat={s['beats_all_features_count']}/{s['station_groups']} | "
            f"beats abs={s['beats_abs_hgbr_count']}/{s['station_groups']} | "
            f"beats best_base={s['beats_best_baseline_count']}/{s['station_groups']}"
        )
