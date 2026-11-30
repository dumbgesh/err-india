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
        _to_float64_nan,
        build_feature_matrix,
        compute_regression_metrics,
        fetch_split_columns,
        fit_station_mapping,
        load_declared_feature_cols,
        sha256_file,
    )
    from src.models.split_datasets import SPLITS_OUTPUT_DIR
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
        _to_float64_nan,
        build_feature_matrix,
        compute_regression_metrics,
        fetch_split_columns,
        fit_station_mapping,
        load_declared_feature_cols,
        sha256_file,
    )
    from split_datasets import SPLITS_OUTPUT_DIR


EXPERIMENT_DIR = Path("data/processed/ml_experiments/hist_gradient_boosting")
POLLUTANTS: tuple[str, ...] = ("PM2.5", "PM10")
MODEL_NAME = "hist_gradient_boosting"

HGBR_HYPERPARAMS: dict[str, Any] = {
    "max_iter": 300,
    "learning_rate": 0.05,
    "max_leaf_nodes": 31,
    "min_samples_leaf": 50,
    "l2_regularization": 1.0,
    "early_stopping": False,
    "random_state": 42,
}

VAL_METRIC_COLUMNS: tuple[str, ...] = (
    "protocol",
    "split",
    "lead_hours_nominal",
    "station_id",
    "parameter_name",
    "model_name",
    "total_eligible_targets",
    "non_null_predictions",
    "coverage_pct",
    "mae",
    "rmse",
    "r2",
    "best_baseline_name",
    "best_baseline_rmse",
    "best_baseline_mae",
    "rmse_diff_vs_best_baseline",
    "rmse_improvement_pct",
    "beats_best_baseline",
)


def _pollutant_slug(parameter_name: str) -> str:
    return parameter_name.lower().replace(".", "")


def _load_best_val_baselines(
    baseline_metrics_csv: Path,
) -> dict[tuple[str, int, str, str], dict[str, Any]]:
    best_by_key: dict[tuple[str, int, str, str], dict[str, Any]] = {}
    if not baseline_metrics_csv.exists():
        return best_by_key

    grouped: dict[tuple[str, int, str, str], list[dict[str, Any]]] = {}
    with open(baseline_metrics_csv, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["split"] != "val" or row["rmse"] == "":
                continue
            key = (
                row["protocol"],
                int(row["lead_hours_nominal"]),
                row["station_id"],
                row["parameter_name"],
            )
            grouped.setdefault(key, []).append(
                {
                    "baseline_name": row["baseline_name"],
                    "rmse": float(row["rmse"]),
                    "mae": float(row["mae"]),
                }
            )

    for key, candidates in grouped.items():
        best_by_key[key] = min(candidates, key=lambda c: (c["rmse"], c["mae"]))
    return best_by_key


def _atomic_write_csv(path: Path, fieldnames: tuple[str, ...], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with open(tmp_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: ("" if r[k] is None else r[k]) for k in fieldnames})
    os.replace(tmp_path, path)


def train_and_validate_single(
    con: duckdb.DuckDBPyConnection,
    protocol: str,
    lead_hours: int,
    parameter_name: str,
    feature_cols: list[str],
    splits_dir: Path,
    model_out_path: Path,
) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """Train one HGBR model on eligible train rows only and predict on val split."""
    train_pq = splits_dir / protocol / f"lead_{lead_hours}h" / "train.parquet"
    val_pq = splits_dir / protocol / f"lead_{lead_hours}h" / "val.parquet"

    train_data = fetch_split_columns(
        con, train_pq, parameter_name, feature_cols, eligible_only=True
    )
    station_mapping = fit_station_mapping(train_data["station_id"].tolist())
    X_train, station_col_idx = build_feature_matrix(train_data, feature_cols, station_mapping)
    y_train = _to_float64_nan(train_data["aq_value"])

    t0 = time.perf_counter()
    model = HistGradientBoostingRegressor(
        **HGBR_HYPERPARAMS,
        categorical_features=[station_col_idx],
    )
    model.fit(X_train, y_train)
    train_sec = round(time.perf_counter() - t0, 3)

    model_out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_model = model_out_path.with_suffix(".joblib.tmp")
    joblib.dump(
        {
            "model": model,
            "station_mapping": station_mapping,
            "feature_cols": feature_cols,
            "categorical_feature_indices": [station_col_idx],
            "protocol": protocol,
            "lead_hours_nominal": lead_hours,
            "parameter_name": parameter_name,
            "hyperparams": HGBR_HYPERPARAMS,
        },
        tmp_model,
    )
    os.replace(tmp_model, model_out_path)

    val_data = fetch_split_columns(
        con, val_pq, parameter_name, feature_cols, eligible_only=False
    )
    X_val, _ = build_feature_matrix(val_data, feature_cols, station_mapping)
    val_preds = model.predict(X_val).astype(np.float64)

    val_out = {
        "weather_model": val_data["weather_model"],
        "station_id": val_data["station_id"],
        "parameter_name": val_data["parameter_name"],
        "valid_timestamp_ist": val_data["valid_timestamp_ist"],
        "origin_timestamp_nominal_ist": val_data["origin_timestamp_nominal_ist"],
        "lead_hours_nominal": val_data["lead_hours_nominal"],
        "aq_value": _to_float64_nan(val_data["aq_value"]),
        "prediction": val_preds,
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
        "train_eligible_rows": int(len(y_train)),
        "val_total_rows": int(len(val_preds)),
        "val_eligible_rows": int(np.sum(val_elig_mask)),
        "training_duration_sec": train_sec,
    }
    return model_info, val_out


def run_hgbr_experiment(
    splits_dir: Path = SPLITS_OUTPUT_DIR,
    output_dir: Path = EXPERIMENT_DIR,
    baseline_metrics_csv: Path = BASELINE_RESULTS_DIR / "baseline_metrics.csv",
) -> dict[str, Any]:
    """Train 12 independent HGBR models and evaluate strictly on validation splits."""
    feature_cols = load_declared_feature_cols()
    best_baselines = _load_best_val_baselines(baseline_metrics_csv)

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
                        output_dir / "models" / protocol / f"lead_{h}h" / f"{slug}_hgbr.joblib"
                    )
                    m_info, val_out = train_and_validate_single(
                        con=con,
                        protocol=protocol,
                        lead_hours=h,
                        parameter_name=param,
                        feature_cols=feature_cols,
                        splits_dir=splits_dir,
                        model_out_path=model_path,
                    )
                    model_records.append(m_info)
                    combined_chunks.append(val_out)

                    # Compute station-level and aggregate validation metrics on eligible rows
                    elig_mask = (val_out["is_training_target_valid"] == True) & (
                        val_out["is_primary_training_eligible"] == True
                    )
                    stations_arr = val_out["station_id"]
                    y_true_all = val_out["aq_value"][elig_mask]
                    y_pred_all = val_out["prediction"][elig_mask]
                    stations_elig = stations_arr[elig_mask]

                    for st in sorted({str(s) for s in stations_elig}):
                        st_mask = stations_elig == st
                        m = compute_regression_metrics(y_true_all[st_mask], y_pred_all[st_mask])
                        b = best_baselines.get((protocol, h, st, param))
                        rmse_diff = round(m["rmse"] - b["rmse"], 6) if (b and m["rmse"] is not None) else None
                        rmse_imp = (
                            round(100.0 * (b["rmse"] - m["rmse"]) / b["rmse"], 4)
                            if (b and m["rmse"] is not None and b["rmse"] > 0)
                            else None
                        )
                        val_metrics_rows.append(
                            {
                                "protocol": protocol,
                                "split": "val",
                                "lead_hours_nominal": h,
                                "station_id": st,
                                "parameter_name": param,
                                "model_name": MODEL_NAME,
                                **m,
                                "best_baseline_name": b["baseline_name"] if b else None,
                                "best_baseline_rmse": b["rmse"] if b else None,
                                "best_baseline_mae": b["mae"] if b else None,
                                "rmse_diff_vs_best_baseline": rmse_diff,
                                "rmse_improvement_pct": rmse_imp,
                                "beats_best_baseline": (m["rmse"] < b["rmse"]) if (b and m["rmse"] is not None) else None,
                            }
                        )

                    agg_m = compute_regression_metrics(y_true_all, y_pred_all)
                    val_metrics_rows.append(
                        {
                            "protocol": protocol,
                            "split": "val",
                            "lead_hours_nominal": h,
                            "station_id": "ALL",
                            "parameter_name": param,
                            "model_name": MODEL_NAME,
                            **agg_m,
                            "best_baseline_name": None,
                            "best_baseline_rmse": None,
                            "best_baseline_mae": None,
                            "rmse_diff_vs_best_baseline": None,
                            "rmse_improvement_pct": None,
                            "beats_best_baseline": None,
                        }
                    )

                # Write combined validation predictions Parquet for (protocol, h)
                merged = {
                    k: np.concatenate([chunk[k] for chunk in combined_chunks])
                    for k in combined_chunks[0]
                }
                con.execute("DROP TABLE IF EXISTS _val_pred_stage")
                con.register("_val_pred_reg", merged)
                val_pq_out = (
                    output_dir / "predictions" / protocol / f"lead_{h}h" / "val_predictions.parquet"
                )
                pred_sql = f"""
                    SELECT
                        '{protocol}' AS protocol,
                        'val' AS split,
                        weather_model,
                        '{MODEL_NAME}' AS model_name,
                        station_id,
                        parameter_name,
                        valid_timestamp_ist,
                        origin_timestamp_nominal_ist,
                        lead_hours_nominal,
                        aq_value,
                        prediction,
                        is_training_target_valid,
                        is_primary_training_eligible
                    FROM _val_pred_reg
                    ORDER BY station_id, parameter_name, valid_timestamp_ist
                """
                val_sha = atomic_duckdb_copy_parquet(con, pred_sql, val_pq_out)
                con.unregister("_val_pred_reg")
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

        val_metrics_csv = output_dir / "val_metrics.csv"
        _atomic_write_csv(val_metrics_csv, VAL_METRIC_COLUMNS, val_metrics_rows)

        underperforming = [
            r
            for r in val_metrics_rows
            if r["station_id"] != "ALL" and r["beats_best_baseline"] is False
        ]
        manifest: dict[str, Any] = {
            "model_name": MODEL_NAME,
            "hyperparams": HGBR_HYPERPARAMS,
            "feature_cols": feature_cols,
            "categorical_predictors": ["station_id"],
            "evaluation_split": "val_only",
            "test_split_accessed": False,
            "total_training_duration_sec": round(time.perf_counter() - total_t0, 3),
            "val_metrics_csv": val_metrics_csv.as_posix(),
            "val_metrics_csv_sha256": sha256_file(val_metrics_csv),
            "models": model_records,
            "validation_prediction_files": val_pred_files,
            "underperforming_vs_best_baseline": underperforming,
        }
        atomic_write_json(output_dir / "experiment_manifest.json", manifest)
        return manifest
    finally:
        con.close()


if __name__ == "__main__":
    m = run_hgbr_experiment()
    print(
        f"Trained {len(m['models'])} models in {m['total_training_duration_sec']}s; "
        f"underperforming station groups: {len(m['underperforming_vs_best_baseline'])}."
    )
