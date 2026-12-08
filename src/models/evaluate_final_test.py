from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import joblib
import numpy as np

try:
    from src.features.build_aligned_dataset import atomic_duckdb_copy_parquet, atomic_write_json
    from src.features.build_features import LEAD_HOURS_LIST
    from src.models.evaluate_baselines import BASELINE_RESULTS_DIR, PROTOCOLS
    from src.models.model_utils import (
        _to_float64_nan,
        build_feature_matrix,
        fetch_split_columns,
        sha256_file,
    )
    from src.models.split_datasets import SPLITS_OUTPUT_DIR
    from src.models.train_feature_ablation import ABLATION_EXPERIMENT_DIR
    from src.models.train_models import (
        EXPERIMENT_DIR as ABS_EXPERIMENT_DIR,
        POLLUTANTS,
        _atomic_write_csv,
        _pollutant_slug,
    )
    from src.models.train_recency_residual_models import RECENCY_EXPERIMENT_DIR
    from src.models.train_residual_models import (
        REFERENCE_COL,
        RESIDUAL_EXPERIMENT_DIR,
        _compare_pair,
        _extended_metrics,
        fetch_residual_split_columns,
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
    from evaluate_baselines import BASELINE_RESULTS_DIR, PROTOCOLS
    from model_utils import (
        _to_float64_nan,
        build_feature_matrix,
        fetch_split_columns,
        sha256_file,
    )
    from split_datasets import SPLITS_OUTPUT_DIR
    from train_feature_ablation import ABLATION_EXPERIMENT_DIR
    from train_models import (
        EXPERIMENT_DIR as ABS_EXPERIMENT_DIR,
        POLLUTANTS,
        _atomic_write_csv,
        _pollutant_slug,
    )
    from train_recency_residual_models import RECENCY_EXPERIMENT_DIR
    from train_residual_models import (
        REFERENCE_COL,
        RESIDUAL_EXPERIMENT_DIR,
        _compare_pair,
        _extended_metrics,
        fetch_residual_split_columns,
        reconstruct_predictions,
    )


FINAL_EVAL_DIR = Path("data/processed/final_evaluation")

FROZEN_CANDIDATES: dict[str, dict[str, Any]] = {
    "abs_hgbr": {
        "kind": "absolute",
        "protocols": PROTOCOLS,
        "pollutants": POLLUTANTS,
        "manifest_path": ABS_EXPERIMENT_DIR / "experiment_manifest.json",
    },
    "res_ctrl": {
        "kind": "residual",
        "protocols": PROTOCOLS,
        "pollutants": POLLUTANTS,
        "manifest_path": RESIDUAL_EXPERIMENT_DIR / "experiment_manifest.json",
    },
    "hl_180d": {
        "kind": "residual",
        "protocols": ("era5_historical",),
        "pollutants": ("PM2.5",),
        "manifest_path": RECENCY_EXPERIMENT_DIR / "experiment_manifest.json",
    },
    "aq_only": {
        "kind": "residual",
        "protocols": ("era5_historical",),
        "pollutants": ("PM2.5",),
        "manifest_path": ABLATION_EXPERIMENT_DIR / "experiment_manifest.json",
    },
}

FINAL_METRIC_COLUMNS: tuple[str, ...] = (
    "eval_scope",
    "protocol",
    "split",
    "lead_hours_nominal",
    "station_id",
    "parameter_name",
    "candidate_name",
    "total_eligible_targets",
    "non_null_predictions",
    "coverage_pct",
    "negative_prediction_count",
    "mae",
    "rmse",
    "r2",
    "mean_bias",
    "best_test_baseline_name",
    "best_test_baseline_rmse",
    "best_test_baseline_mae",
    "rmse_diff_vs_best_baseline",
    "rmse_imp_pct_vs_best_baseline",
    "beats_best_baseline",
)


def _resolve_model_entry(
    manifest_path: Path,
    candidate_name: str,
    protocol: str,
    lead_hours: int,
    parameter_name: str,
) -> dict[str, Any]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in manifest["models"]:
        if (
            entry["protocol"] == protocol
            and int(entry["lead_hours_nominal"]) == lead_hours
            and entry["parameter_name"] == parameter_name
            and (
                candidate_name in ("abs_hgbr", "res_ctrl")
                or entry.get("variant") == candidate_name
            )
        ):
            return entry
    raise KeyError(
        f"Model entry not found for {candidate_name} ({protocol}, {lead_hours}h, {parameter_name})"
    )


def _predict_candidate_on_test(
    con: duckdb.DuckDBPyConnection,
    candidate_name: str,
    kind: str,
    model_entry: dict[str, Any],
    test_pq: Path,
    parameter_name: str,
) -> dict[str, np.ndarray]:
    model_path = Path(model_entry["model_path"])
    actual_sha = sha256_file(model_path)
    if actual_sha != model_entry["model_sha256"]:
        raise ValueError(
            f"Checksum mismatch for frozen model {model_path}: {actual_sha} != {model_entry['model_sha256']}"
        )

    artifact = joblib.load(model_path)
    model = artifact["model"]
    feature_cols: list[str] = list(artifact["feature_cols"])
    station_mapping: dict[str, int] = dict(artifact["station_mapping"])

    if kind == "residual":
        test_data = fetch_residual_split_columns(
            con, test_pq, parameter_name, feature_cols, require_eligible_and_ref=False
        )
        X_test, _ = build_feature_matrix(test_data, feature_cols, station_mapping)
        y_abs = _to_float64_nan(test_data["aq_value"])
        ref_val = _to_float64_nan(test_data[REFERENCE_COL])
        pred_res = model.predict(X_test).astype(np.float64)
        final_pred = reconstruct_predictions(pred_res, ref_val)
        return {
            "weather_model": test_data["weather_model"],
            "station_id": test_data["station_id"],
            "parameter_name": test_data["parameter_name"],
            "valid_timestamp_ist": test_data["valid_timestamp_ist"],
            "origin_timestamp_nominal_ist": test_data["origin_timestamp_nominal_ist"],
            "lead_hours_nominal": test_data["lead_hours_nominal"],
            "aq_value": y_abs,
            REFERENCE_COL: ref_val,
            "residual_target": y_abs - ref_val,
            "predicted_residual": pred_res,
            "prediction": final_pred,
            "is_training_target_valid": test_data["is_training_target_valid"],
            "is_primary_training_eligible": test_data["is_primary_training_eligible"],
        }

    test_data = fetch_split_columns(
        con, test_pq, parameter_name, feature_cols, eligible_only=False
    )
    X_test, _ = build_feature_matrix(test_data, feature_cols, station_mapping)
    y_abs = _to_float64_nan(test_data["aq_value"])
    final_pred = model.predict(X_test).astype(np.float64)
    return {
        "weather_model": test_data["weather_model"],
        "station_id": test_data["station_id"],
        "parameter_name": test_data["parameter_name"],
        "valid_timestamp_ist": test_data["valid_timestamp_ist"],
        "origin_timestamp_nominal_ist": test_data["origin_timestamp_nominal_ist"],
        "lead_hours_nominal": test_data["lead_hours_nominal"],
        "aq_value": y_abs,
        "prediction": final_pred,
        "is_training_target_valid": test_data["is_training_target_valid"],
        "is_primary_training_eligible": test_data["is_primary_training_eligible"],
    }


def _evaluate_group(
    eval_scope: str,
    protocol: str,
    lead_hours: int,
    station_id: str,
    parameter_name: str,
    candidate_name: str,
    y_true: np.ndarray,
    y_pred: np.ndarray,
    best_base_name: str | None = None,
    y_base: np.ndarray | None = None,
) -> dict[str, Any]:
    cm = _extended_metrics(y_true, y_pred)
    bm = _extended_metrics(y_true, y_base) if y_base is not None else None
    diff, imp, beats = _compare_pair(cm["rmse"], bm["rmse"] if bm else None)
    return {
        "eval_scope": eval_scope,
        "protocol": protocol,
        "split": "test",
        "lead_hours_nominal": lead_hours,
        "station_id": station_id,
        "parameter_name": parameter_name,
        "candidate_name": candidate_name,
        **cm,
        "best_test_baseline_name": best_base_name,
        "best_test_baseline_rmse": bm["rmse"] if bm else None,
        "best_test_baseline_mae": bm["mae"] if bm else None,
        "rmse_diff_vs_best_baseline": diff,
        "rmse_imp_pct_vs_best_baseline": imp,
        "beats_best_baseline": beats,
    }


def run_final_test_evaluation(
    splits_dir: Path = SPLITS_OUTPUT_DIR,
    output_dir: Path = FINAL_EVAL_DIR,
    baseline_results_dir: Path = BASELINE_RESULTS_DIR,
) -> dict[str, Any]:
    """Run one-shot locked test evaluation for all frozen candidates."""
    con = duckdb.connect()
    try:
        verified_models: list[dict[str, Any]] = []
        pred_files: list[dict[str, Any]] = []
        pred_file_lookup: dict[tuple[str, str, int], Path] = {}

        # 1. Generate test_predictions.parquet for every frozen candidate
        for cand_name, cfg in FROZEN_CANDIDATES.items():
            for protocol in cfg["protocols"]:
                for h in LEAD_HOURS_LIST:
                    test_pq = splits_dir / protocol / f"lead_{h}h" / "test.parquet"
                    chunks: list[dict[str, np.ndarray]] = []
                    for param in cfg["pollutants"]:
                        entry = _resolve_model_entry(
                            cfg["manifest_path"], cand_name, protocol, h, param
                        )
                        verified_models.append(
                            {
                                "candidate_name": cand_name,
                                "protocol": protocol,
                                "lead_hours_nominal": h,
                                "parameter_name": param,
                                "model_path": entry["model_path"],
                                "verified_model_sha256": entry["model_sha256"],
                            }
                        )
                        chunks.append(
                            _predict_candidate_on_test(
                                con, cand_name, cfg["kind"], entry, test_pq, param
                            )
                        )

                    merged = {
                        k: np.concatenate([c[k] for c in chunks]) for k in chunks[0]
                    }
                    con.register("_final_test_reg", merged)
                    out_pq = (
                        output_dir / "predictions" / cand_name / protocol / f"lead_{h}h" / "test_predictions.parquet"
                    )
                    cols_sql = (
                        f"'{cand_name}' AS candidate_name, '{protocol}' AS protocol, 'test' AS split, "
                        "weather_model, station_id, parameter_name, valid_timestamp_ist, "
                        "origin_timestamp_nominal_ist, lead_hours_nominal, aq_value, "
                        + (
                            f"{REFERENCE_COL}, residual_target, predicted_residual, "
                            if cfg["kind"] == "residual"
                            else ""
                        )
                        + "prediction, is_training_target_valid, is_primary_training_eligible"
                    )
                    sql = (
                        f"SELECT {cols_sql} FROM _final_test_reg "
                        "ORDER BY station_id, parameter_name, valid_timestamp_ist"
                    )
                    sha = atomic_duckdb_copy_parquet(con, sql, out_pq)
                    con.unregister("_final_test_reg")
                    pred_file_lookup[(cand_name, protocol, h)] = out_pq
                    pred_files.append(
                        {
                            "candidate_name": cand_name,
                            "protocol": protocol,
                            "lead_hours_nominal": h,
                            "split": "test",
                            "output_path": out_pq.as_posix(),
                            "sha256": sha,
                            "total_rows": int(len(merged["prediction"])),
                        }
                    )

        # 2. Compute full_eligible & matched_168h metrics per (protocol, horizon, pollutant)
        metrics_rows: list[dict[str, Any]] = []
        for protocol in PROTOCOLS:
            for h in LEAD_HOURS_LIST:
                base_pq = baseline_results_dir / "predictions" / protocol / f"lead_{h}h" / "test_predictions.parquet"
                abs_pq = pred_file_lookup[("abs_hgbr", protocol, h)]
                res_pq = pred_file_lookup[("res_ctrl", protocol, h)]

                extra_joins = ""
                extra_cols = ""
                active_cands = ["abs_hgbr", "res_ctrl"]
                if protocol == "era5_historical":
                    h180_pq = pred_file_lookup[("hl_180d", protocol, h)]
                    aq_pq = pred_file_lookup[("aq_only", protocol, h)]
                    extra_joins = (
                        f" LEFT JOIN read_parquet('{h180_pq.as_posix()}') h180 USING (station_id, parameter_name, valid_timestamp_ist)"
                        f" LEFT JOIN read_parquet('{aq_pq.as_posix()}') aq USING (station_id, parameter_name, valid_timestamp_ist)"
                    )
                    extra_cols = ", h180.prediction AS hl_180d, aq.prediction AS aq_only"
                    active_cands += ["hl_180d", "aq_only"]

                d = con.execute(
                    f"""
                    SELECT
                        r.station_id,
                        r.parameter_name,
                        r.aq_value,
                        a.prediction AS abs_hgbr,
                        r.prediction AS res_ctrl,
                        b1.prediction AS origin_persistence,
                        b2.prediction AS rolling_mean_168h,
                        b3.prediction AS seasonal_diurnal_climatology
                        {extra_cols}
                    FROM read_parquet('{res_pq.as_posix()}') r
                    JOIN read_parquet('{abs_pq.as_posix()}') a USING (station_id, parameter_name, valid_timestamp_ist)
                    LEFT JOIN read_parquet('{base_pq.as_posix()}') b1
                      ON r.station_id=b1.station_id AND r.parameter_name=b1.parameter_name
                     AND r.valid_timestamp_ist=b1.valid_timestamp_ist AND b1.baseline_name='origin_persistence'
                    LEFT JOIN read_parquet('{base_pq.as_posix()}') b2
                      ON r.station_id=b2.station_id AND r.parameter_name=b2.parameter_name
                     AND r.valid_timestamp_ist=b2.valid_timestamp_ist AND b2.baseline_name='rolling_mean_168h'
                    LEFT JOIN read_parquet('{base_pq.as_posix()}') b3
                      ON r.station_id=b3.station_id AND r.parameter_name=b3.parameter_name
                     AND r.valid_timestamp_ist=b3.valid_timestamp_ist AND b3.baseline_name='seasonal_diurnal_climatology'
                    {extra_joins}
                    WHERE r.is_training_target_valid = TRUE
                      AND r.is_primary_training_eligible = TRUE
                      AND r.aq_value IS NOT NULL
                    ORDER BY r.station_id, r.parameter_name, r.valid_timestamp_ist
                    """
                ).fetchnumpy()

                st_arr = d["station_id"]
                pm_arr = d["parameter_name"]
                y_true = _to_float64_nan(d["aq_value"])
                preds: dict[str, np.ndarray] = {
                    "abs_hgbr": _to_float64_nan(d["abs_hgbr"]),
                    "res_ctrl": _to_float64_nan(d["res_ctrl"]),
                    "origin_persistence": _to_float64_nan(d["origin_persistence"]),
                    "rolling_mean_168h": _to_float64_nan(d["rolling_mean_168h"]),
                    "seasonal_diurnal_climatology": _to_float64_nan(d["seasonal_diurnal_climatology"]),
                }
                if protocol == "era5_historical":
                    preds["hl_180d"] = _to_float64_nan(d["hl_180d"])
                    preds["aq_only"] = _to_float64_nan(d["aq_only"])

                for param in POLLUTANTS:
                    pm_mask = pm_arr == param
                    cands_for_param = [
                        c
                        for c in active_cands
                        if param in FROZEN_CANDIDATES[c]["pollutants"]
                    ] + ["origin_persistence", "rolling_mean_168h", "seasonal_diurnal_climatology"]
                    m168_mask = pm_mask & (~np.isnan(preds["res_ctrl"]))

                    # Identify best baseline on matched_168h ALL aggregate (by RMSE)
                    base_all_scores = []
                    for bn in ("origin_persistence", "rolling_mean_168h", "seasonal_diurnal_climatology"):
                        bm = _extended_metrics(y_true[m168_mask], preds[bn][m168_mask])
                        if bm["rmse"] is not None:
                            base_all_scores.append((bm["rmse"], bn))
                    best_all_bn = min(base_all_scores)[1] if base_all_scores else None

                    for st in sorted({str(s) for s in st_arr[pm_mask]}):
                        st_mask = pm_mask & (st_arr == st)
                        st_m168 = st_mask & (~np.isnan(preds["res_ctrl"]))

                        st_base_scores = []
                        for bn in ("origin_persistence", "rolling_mean_168h", "seasonal_diurnal_climatology"):
                            bm = _extended_metrics(y_true[st_mask], preds[bn][st_mask])
                            if bm["rmse"] is not None:
                                st_base_scores.append((bm["rmse"], bn))
                        best_st_bn = min(st_base_scores)[1] if st_base_scores else None

                        for cname in cands_for_param:
                            metrics_rows.append(
                                _evaluate_group(
                                    "full_eligible", protocol, h, st, param, cname,
                                    y_true[st_mask], preds[cname][st_mask],
                                    best_st_bn, preds[best_st_bn][st_mask] if best_st_bn else None,
                                )
                            )
                            metrics_rows.append(
                                _evaluate_group(
                                    "matched_168h", protocol, h, st, param, cname,
                                    y_true[st_m168], preds[cname][st_m168],
                                    "rolling_mean_168h", preds["rolling_mean_168h"][st_m168],
                                )
                            )

                    for cname in cands_for_param:
                        metrics_rows.append(
                            _evaluate_group(
                                "full_eligible", protocol, h, "ALL", param, cname,
                                y_true[pm_mask], preds[cname][pm_mask],
                                best_all_bn, preds[best_all_bn][pm_mask] if best_all_bn else None,
                            )
                        )
                        metrics_rows.append(
                            _evaluate_group(
                                "matched_168h", protocol, h, "ALL", param, cname,
                                y_true[m168_mask], preds[cname][m168_mask],
                                "rolling_mean_168h", preds["rolling_mean_168h"][m168_mask],
                            )
                        )

        metrics_csv = output_dir / "final_test_metrics.csv"
        _atomic_write_csv(metrics_csv, FINAL_METRIC_COLUMNS, metrics_rows)

        manifest: dict[str, Any] = {
            "evaluation_split": "test_locked_final",
            "frozen_candidates": {
                k: {
                    "kind": v["kind"],
                    "protocols": list(v["protocols"]),
                    "pollutants": list(v["pollutants"]),
                }
                for k, v in FROZEN_CANDIDATES.items()
            },
            "icon_2026_test_limitation": "ICON Global 2026 test split contains site_5399 only (site_5102 ended 2025-09-01, site_5106 ended 2025-08-30).",
            "verified_frozen_models": verified_models,
            "test_prediction_files": pred_files,
            "final_test_metrics_csv": metrics_csv.as_posix(),
            "final_test_metrics_csv_sha256": sha256_file(metrics_csv),
            "metrics_row_count": len(metrics_rows),
        }
        atomic_write_json(output_dir / "final_evaluation_manifest.json", manifest)
        return manifest
    finally:
        con.close()


if __name__ == "__main__":
    m = run_final_test_evaluation()
    print(
        f"Evaluated {len(m['verified_frozen_models'])} frozen model artifacts across "
        f"{len(m['test_prediction_files'])} test prediction files ({m['metrics_row_count']} metric rows)."
    )
