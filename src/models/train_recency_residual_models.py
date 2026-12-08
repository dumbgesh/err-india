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
    from src.features.build_aligned_dataset import atomic_duckdb_copy_parquet, atomic_write_json
    from src.features.build_features import LEAD_HOURS_LIST
    from src.models.evaluate_baselines import BASELINE_RESULTS_DIR
    from src.models.model_utils import (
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
    from build_aligned_dataset import atomic_duckdb_copy_parquet, atomic_write_json
    from build_features import LEAD_HOURS_LIST
    from evaluate_baselines import BASELINE_RESULTS_DIR
    from model_utils import (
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


RECENCY_EXPERIMENT_DIR = Path("data/processed/ml_experiments/hist_gradient_boosting_residual_recency")
PROTOCOL = "era5_historical"
MIN_SEASON_ROWS = 500

VARIANTS: dict[str, dict[str, Any]] = {
    "hl_180d": {"kind": "recency", "half_life_days": 180.0, "window_start": None},
    "hl_365d": {"kind": "recency", "half_life_days": 365.0, "window_start": None},
    "hl_730d": {"kind": "recency", "half_life_days": 730.0, "window_start": None},
    "roll_24m": {"kind": "rolling", "half_life_days": None, "window_start": "2022-01-01 00:00:00"},
    "roll_36m": {"kind": "rolling", "half_life_days": None, "window_start": "2021-01-01 00:00:00"},
}

RECENCY_VAL_METRIC_COLUMNS: tuple[str, ...] = (
    "variant",
    "eval_scope",
    "protocol",
    "split",
    "lead_hours_nominal",
    "station_id",
    "parameter_name",
    "train_used_rows",
    "effective_sample_size",
    "total_eligible_targets",
    "non_null_predictions",
    "coverage_pct",
    "negative_prediction_count",
    "mae",
    "rmse",
    "r2",
    "mean_bias",
    "ctrl_res_rmse",
    "ctrl_res_mae",
    "ctrl_res_mean_bias",
    "rmse_diff_vs_ctrl_res",
    "rmse_imp_pct_vs_ctrl_res",
    "beats_ctrl_res",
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


def compute_recency_weights(
    timestamps: np.ndarray,
    half_life_days: float,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Compute normalized exponential decay weights (mean=1.0) and N_eff from training timestamps."""
    if half_life_days <= 0:
        raise ValueError(f"half_life_days must be positive, got {half_life_days}")
    if len(timestamps) == 0:
        raise ValueError("Cannot compute recency weights on empty timestamps.")

    max_ts = timestamps.max()
    age_days = (max_ts - timestamps).astype("timedelta64[s]").astype(np.float64) / 86400.0
    raw = np.exp(-np.log(2.0) * age_days / float(half_life_days))
    weights = raw / float(np.mean(raw))
    n_eff = float((np.sum(weights) ** 2) / np.sum(weights ** 2))
    stats = {
        "max_train_timestamp_ist": str(max_ts),
        "max_age_days": round(float(age_days.max()), 3),
        "half_life_days": float(half_life_days),
        "weight_min": round(float(weights.min()), 6),
        "weight_max": round(float(weights.max()), 6),
        "weight_mean": round(float(weights.mean()), 6),
        "effective_sample_size": round(n_eff, 2),
    }
    return weights, stats


def fetch_windowed_train_columns(
    con: duckdb.DuckDBPyConnection,
    parquet_path: Path,
    parameter_name: str,
    predictor_cols: list[str],
    window_start: str | None,
) -> tuple[dict[str, np.ndarray], dict[str, dict[int, int]]]:
    """Fetch eligible non-null-ref training rows (optionally windowed) and seasonal coverage."""
    meta_and_ref = [
        "station_id",
        "valid_timestamp_ist",
        "season_code",
        "aq_value",
        REFERENCE_COL,
    ]
    select_cols = ", ".join(meta_and_ref + predictor_cols)
    where_parts = [
        "parameter_name = ?",
        "is_training_target_valid = TRUE",
        "is_primary_training_eligible = TRUE",
        "aq_value IS NOT NULL",
        f"{REFERENCE_COL} IS NOT NULL",
    ]
    if window_start is not None:
        where_parts.append(f"valid_timestamp_ist >= TIMESTAMP '{window_start}'")
    where_clause = "WHERE " + " AND ".join(where_parts)

    cov_rows = con.execute(
        f"""
        SELECT station_id, season_code, COUNT(*)
        FROM read_parquet('{parquet_path.as_posix()}')
        {where_clause}
        GROUP BY station_id, season_code
        ORDER BY station_id, season_code
        """,
        [parameter_name],
    ).fetchall()
    seasonal_cov: dict[str, dict[int, int]] = {}
    for st, sc, cnt in cov_rows:
        seasonal_cov.setdefault(str(st), {})[int(sc)] = int(cnt)

    for st in ("site_5102", "site_5106", "site_5399"):
        st_seasons = seasonal_cov.get(st, {})
        for sc in (0, 1, 2, 3):
            if st_seasons.get(sc, 0) < MIN_SEASON_ROWS:
                raise ValueError(
                    f"Insufficient seasonal coverage for {st} season_code={sc} "
                    f"(window_start={window_start}): {st_seasons.get(sc, 0)} < {MIN_SEASON_ROWS}"
                )

    data = con.execute(
        f"""
        SELECT {select_cols}
        FROM read_parquet('{parquet_path.as_posix()}')
        {where_clause}
        ORDER BY station_id, valid_timestamp_ist
        """,
        [parameter_name],
    ).fetchnumpy()
    return data, seasonal_cov


def _build_comparison_row(
    variant: str,
    eval_scope: str,
    lead_hours: int,
    station_id: str,
    parameter_name: str,
    train_used_rows: int,
    n_eff: float,
    y_true: np.ndarray,
    y_var: np.ndarray,
    y_ctrl: np.ndarray,
    y_abs: np.ndarray,
    best_base_name: str | None = None,
    y_base: np.ndarray | None = None,
) -> dict[str, Any]:
    vm = _extended_metrics(y_true, y_var)
    cm = _extended_metrics(y_true, y_ctrl)
    am = _extended_metrics(y_true, y_abs)
    bm = _extended_metrics(y_true, y_base) if y_base is not None else None

    c_diff, c_imp, c_beats = _compare_pair(vm["rmse"], cm["rmse"])
    a_diff, a_imp, a_beats = _compare_pair(vm["rmse"], am["rmse"])
    b_diff, b_imp, b_beats = _compare_pair(vm["rmse"], bm["rmse"] if bm else None)

    return {
        "variant": variant,
        "eval_scope": eval_scope,
        "protocol": PROTOCOL,
        "split": "val",
        "lead_hours_nominal": lead_hours,
        "station_id": station_id,
        "parameter_name": parameter_name,
        "train_used_rows": train_used_rows,
        "effective_sample_size": round(n_eff, 2),
        **vm,
        "ctrl_res_rmse": cm["rmse"],
        "ctrl_res_mae": cm["mae"],
        "ctrl_res_mean_bias": cm["mean_bias"],
        "rmse_diff_vs_ctrl_res": c_diff,
        "rmse_imp_pct_vs_ctrl_res": c_imp,
        "beats_ctrl_res": c_beats,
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


def run_recency_experiment(
    splits_dir: Path = SPLITS_OUTPUT_DIR,
    output_dir: Path = RECENCY_EXPERIMENT_DIR,
    ctrl_res_dir: Path = RESIDUAL_EXPERIMENT_DIR,
    abs_dir: Path = ABS_EXPERIMENT_DIR,
    baseline_results_dir: Path = BASELINE_RESULTS_DIR,
) -> dict[str, Any]:
    """Train 30 ERA5 recency-weighted & rolling-window residual HGBR models and evaluate on val."""
    predictor_cols = load_residual_predictor_cols()
    best_baselines = _load_best_val_baselines(baseline_results_dir / "baseline_metrics.csv")

    con = duckdb.connect()
    try:
        total_t0 = time.perf_counter()
        model_records: list[dict[str, Any]] = []
        val_pred_files: list[dict[str, Any]] = []
        val_metrics_rows: list[dict[str, Any]] = []

        for var_name, vcfg in VARIANTS.items():
            for h in LEAD_HOURS_LIST:
                train_pq = splits_dir / PROTOCOL / f"lead_{h}h" / "train.parquet"
                val_pq = splits_dir / PROTOCOL / f"lead_{h}h" / "val.parquet"

                combined_chunks: list[dict[str, np.ndarray]] = []
                train_stats_by_param: dict[str, tuple[int, float]] = {}

                for param in POLLUTANTS:
                    train_data, seasonal_cov = fetch_windowed_train_columns(
                        con=con,
                        parquet_path=train_pq,
                        parameter_name=param,
                        predictor_cols=predictor_cols,
                        window_start=vcfg["window_start"],
                    )
                    station_mapping = fit_station_mapping(train_data["station_id"].tolist())
                    X_train, station_col_idx = build_feature_matrix(
                        train_data, predictor_cols, station_mapping
                    )
                    y_train_res = _to_float64_nan(train_data["aq_value"]) - _to_float64_nan(
                        train_data[REFERENCE_COL]
                    )

                    if vcfg["half_life_days"] is not None:
                        sample_weight, w_stats = compute_recency_weights(
                            train_data["valid_timestamp_ist"], vcfg["half_life_days"]
                        )
                        n_eff = float(w_stats["effective_sample_size"])
                    else:
                        sample_weight = None
                        n_eff = float(len(y_train_res))
                        w_stats = {
                            "max_train_timestamp_ist": str(train_data["valid_timestamp_ist"].max()),
                            "window_start": vcfg["window_start"],
                            "effective_sample_size": round(n_eff, 2),
                        }

                    train_stats_by_param[param] = (int(len(y_train_res)), n_eff)

                    t0 = time.perf_counter()
                    model = HistGradientBoostingRegressor(
                        **HGBR_HYPERPARAMS,
                        categorical_features=[station_col_idx],
                    )
                    model.fit(X_train, y_train_res, sample_weight=sample_weight)
                    train_sec = round(time.perf_counter() - t0, 3)

                    slug = _pollutant_slug(param)
                    model_path = (
                        output_dir / "models" / var_name / PROTOCOL / f"lead_{h}h" / f"{slug}_hgbr.joblib"
                    )
                    model_path.parent.mkdir(parents=True, exist_ok=True)
                    tmp_model = model_path.with_suffix(".joblib.tmp")
                    joblib.dump(
                        {
                            "model": model,
                            "variant": var_name,
                            "variant_config": vcfg,
                            "station_mapping": station_mapping,
                            "feature_cols": predictor_cols,
                            "excluded_reference_col": REFERENCE_COL,
                            "categorical_feature_indices": [station_col_idx],
                            "protocol": PROTOCOL,
                            "lead_hours_nominal": h,
                            "parameter_name": param,
                            "hyperparams": HGBR_HYPERPARAMS,
                            "weight_stats": w_stats,
                        },
                        tmp_model,
                    )
                    os.replace(tmp_model, model_path)

                    model_records.append(
                        {
                            "variant": var_name,
                            "variant_kind": vcfg["kind"],
                            "half_life_days": vcfg["half_life_days"],
                            "window_start": vcfg["window_start"],
                            "protocol": PROTOCOL,
                            "lead_hours_nominal": h,
                            "parameter_name": param,
                            "model_path": model_path.as_posix(),
                            "model_sha256": sha256_file(model_path),
                            "station_encoding": station_mapping,
                            "train_used_rows": int(len(y_train_res)),
                            "weight_stats": w_stats,
                            "seasonal_coverage": seasonal_cov,
                            "training_duration_sec": train_sec,
                        }
                    )

                    val_data = fetch_residual_split_columns(
                        con, val_pq, param, predictor_cols, require_eligible_and_ref=False
                    )
                    X_val, _ = build_feature_matrix(val_data, predictor_cols, station_mapping)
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
                con.register("_rec_val_reg", merged)
                val_pq_out = (
                    output_dir / "predictions" / var_name / PROTOCOL / f"lead_{h}h" / "val_predictions.parquet"
                )
                pred_sql = f"""
                    SELECT
                        '{var_name}' AS variant,
                        '{PROTOCOL}' AS protocol,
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
                    FROM _rec_val_reg
                    ORDER BY station_id, parameter_name, valid_timestamp_ist
                """
                val_sha = atomic_duckdb_copy_parquet(con, pred_sql, val_pq_out)
                con.unregister("_rec_val_reg")
                val_pred_files.append(
                    {
                        "variant": var_name,
                        "protocol": PROTOCOL,
                        "lead_hours_nominal": h,
                        "split": "val",
                        "output_path": val_pq_out.as_posix(),
                        "sha256": val_sha,
                        "total_rows": int(len(merged["prediction"])),
                    }
                )

                ctrl_pq = ctrl_res_dir / "predictions" / PROTOCOL / f"lead_{h}h" / "val_predictions.parquet"
                abs_pq = abs_dir / "predictions" / PROTOCOL / f"lead_{h}h" / "val_predictions.parquet"
                base_pq = baseline_results_dir / "predictions" / PROTOCOL / f"lead_{h}h" / "val_predictions.parquet"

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
                    tr_rows, tr_neff = train_stats_by_param[param]
                    for st in sorted({str(s) for s in st_arr[pm_mask]}):
                        st_mask = pm_mask & (st_arr == st)
                        b_info = best_baselines.get((PROTOCOL, h, st, param))
                        b_name = b_info["baseline_name"] if b_info else None
                        y_base = base_map.get(b_name) if b_name else None

                        val_metrics_rows.append(
                            _build_comparison_row(
                                var_name, "full_eligible", h, st, param, tr_rows, tr_neff,
                                y_true[st_mask], y_var[st_mask], y_ctrl[st_mask], y_abs[st_mask],
                                b_name, y_base[st_mask] if y_base is not None else None,
                            )
                        )
                        match_mask = st_mask & (~np.isnan(y_var)) & (~np.isnan(y_ctrl)) & (~np.isnan(y_abs))
                        if y_base is not None:
                            match_mask = match_mask & (~np.isnan(y_base))
                        val_metrics_rows.append(
                            _build_comparison_row(
                                var_name, "matched_subset", h, st, param, tr_rows, tr_neff,
                                y_true[match_mask], y_var[match_mask], y_ctrl[match_mask], y_abs[match_mask],
                                b_name, y_base[match_mask] if y_base is not None else None,
                            )
                        )

                    val_metrics_rows.append(
                        _build_comparison_row(
                            var_name, "full_eligible", h, "ALL", param, tr_rows, tr_neff,
                            y_true[pm_mask], y_var[pm_mask], y_ctrl[pm_mask], y_abs[pm_mask],
                        )
                    )
                    agg_match = pm_mask & (~np.isnan(y_var)) & (~np.isnan(y_ctrl)) & (~np.isnan(y_abs))
                    val_metrics_rows.append(
                        _build_comparison_row(
                            var_name, "matched_subset", h, "ALL", param, tr_rows, tr_neff,
                            y_true[agg_match], y_var[agg_match], y_ctrl[agg_match], y_abs[agg_match],
                        )
                    )

        val_metrics_csv = output_dir / "val_metrics.csv"
        _atomic_write_csv(val_metrics_csv, RECENCY_VAL_METRIC_COLUMNS, val_metrics_rows)

        summary_by_variant: dict[str, Any] = {}
        for var_name in VARIANTS:
            m_rows = [
                r
                for r in val_metrics_rows
                if r["variant"] == var_name and r["eval_scope"] == "matched_subset" and r["station_id"] != "ALL"
            ]
            summary_by_variant[var_name] = {
                "station_groups": len(m_rows),
                "beats_ctrl_res_count": sum(1 for r in m_rows if r["beats_ctrl_res"] is True),
                "beats_abs_hgbr_count": sum(1 for r in m_rows if r["beats_abs_hgbr"] is True),
                "beats_best_baseline_count": sum(1 for r in m_rows if r["beats_best_baseline"] is True),
            }

        manifest: dict[str, Any] = {
            "protocol": PROTOCOL,
            "variants": VARIANTS,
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
            "summary_by_variant": summary_by_variant,
        }
        atomic_write_json(output_dir / "experiment_manifest.json", manifest)
        return manifest
    finally:
        con.close()


if __name__ == "__main__":
    m = run_recency_experiment()
    print(f"Trained {len(m['models'])} ERA5 models in {m['total_training_duration_sec']}s.")
    for v, s in m["summary_by_variant"].items():
        print(
            f"  {v:8s} | beats ctrl_res={s['beats_ctrl_res_count']}/{s['station_groups']} | "
            f"beats abs={s['beats_abs_hgbr_count']}/{s['station_groups']} | "
            f"beats best_base={s['beats_best_baseline_count']}/{s['station_groups']}"
        )
