from __future__ import annotations

import csv
import os
from pathlib import Path
from typing import Any

import duckdb

try:
    from src.features.build_aligned_dataset import atomic_duckdb_copy_parquet, atomic_write_json
    from src.features.build_features import LEAD_HOURS_LIST
    from src.models.baselines import BASELINE_NAMES, build_predictions_sql, fit_climatology
    from src.models.split_datasets import SPLITS_OUTPUT_DIR
except ImportError:
    from pathlib import Path as _P
    import sys as _sys

    _ROOT = _P(__file__).resolve().parents[1]
    _sys.path.insert(0, str(_ROOT / "features"))
    _sys.path.insert(0, str(_ROOT / "models"))
    from build_aligned_dataset import atomic_duckdb_copy_parquet, atomic_write_json
    from build_features import LEAD_HOURS_LIST
    from baselines import BASELINE_NAMES, build_predictions_sql, fit_climatology
    from split_datasets import SPLITS_OUTPUT_DIR


BASELINE_RESULTS_DIR = Path("data/processed/baseline_results")
PROTOCOLS: tuple[str, ...] = ("era5_historical", "icon_global_backtest")
EVAL_SPLITS: tuple[str, ...] = ("val", "test")

METRIC_COLUMNS: tuple[str, ...] = (
    "protocol",
    "split",
    "weather_model",
    "lead_hours_nominal",
    "station_id",
    "parameter_name",
    "baseline_name",
    "total_eligible_targets",
    "non_null_predictions",
    "coverage_pct",
    "mae",
    "rmse",
    "r2",
)


def compute_metrics(
    con: duckdb.DuckDBPyConnection,
    predictions_source: str,
    source_is_parquet: bool = True,
) -> list[dict[str, Any]]:
    """Compute MAE, RMSE, R^2, and coverage on QA-eligible targets only.

    NULL predictions are excluded from error metrics (never zero-filled)
    while still counted in total_eligible_targets for coverage reporting.
    R^2 is returned as None when n < 2 or target variance is zero.
    """
    from_clause = f"read_parquet('{predictions_source}')" if source_is_parquet else predictions_source
    rows = con.execute(
        f"""
        WITH eligible AS (
            SELECT
                protocol,
                split,
                weather_model,
                lead_hours_nominal,
                station_id,
                parameter_name,
                baseline_name,
                aq_value,
                prediction
            FROM {from_clause}
            WHERE is_training_target_valid = TRUE
              AND is_primary_training_eligible = TRUE
              AND aq_value IS NOT NULL
        ),
        group_stats AS (
            SELECT
                protocol,
                split,
                weather_model,
                lead_hours_nominal,
                station_id,
                parameter_name,
                baseline_name,
                COUNT(*) AS total_eligible_targets,
                COUNT(prediction) AS non_null_predictions,
                AVG(aq_value) FILTER (WHERE prediction IS NOT NULL) AS y_mean_eval
            FROM eligible
            GROUP BY
                protocol, split, weather_model, lead_hours_nominal,
                station_id, parameter_name, baseline_name
        ),
        errors AS (
            SELECT
                e.protocol,
                e.split,
                e.weather_model,
                e.lead_hours_nominal,
                e.station_id,
                e.parameter_name,
                e.baseline_name,
                g.total_eligible_targets,
                g.non_null_predictions,
                AVG(ABS(e.aq_value - e.prediction)) FILTER (WHERE e.prediction IS NOT NULL) AS mae,
                SQRT(AVG(POWER(e.aq_value - e.prediction, 2)) FILTER (WHERE e.prediction IS NOT NULL)) AS rmse,
                SUM(POWER(e.aq_value - e.prediction, 2)) FILTER (WHERE e.prediction IS NOT NULL) AS ss_res,
                SUM(POWER(e.aq_value - g.y_mean_eval, 2)) FILTER (WHERE e.prediction IS NOT NULL) AS ss_tot
            FROM eligible AS e
            JOIN group_stats AS g
              ON e.protocol = g.protocol
             AND e.split = g.split
             AND e.weather_model = g.weather_model
             AND e.lead_hours_nominal = g.lead_hours_nominal
             AND e.station_id = g.station_id
             AND e.parameter_name = g.parameter_name
             AND e.baseline_name = g.baseline_name
            GROUP BY
                e.protocol, e.split, e.weather_model, e.lead_hours_nominal,
                e.station_id, e.parameter_name, e.baseline_name,
                g.total_eligible_targets, g.non_null_predictions
        )
        SELECT
            protocol,
            split,
            weather_model,
            lead_hours_nominal,
            station_id,
            parameter_name,
            baseline_name,
            total_eligible_targets,
            non_null_predictions,
            CASE
                WHEN total_eligible_targets > 0
                THEN 100.0 * non_null_predictions / total_eligible_targets
                ELSE 0.0
            END AS coverage_pct,
            mae,
            rmse,
            CASE
                WHEN non_null_predictions < 2 OR ss_tot IS NULL OR ss_tot = 0.0
                THEN NULL
                ELSE 1.0 - (ss_res / ss_tot)
            END AS r2
        FROM errors
        ORDER BY
            protocol, split, lead_hours_nominal, station_id, parameter_name, baseline_name
        """
    ).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        item = dict(zip(METRIC_COLUMNS, row))
        item["lead_hours_nominal"] = int(item["lead_hours_nominal"])
        item["total_eligible_targets"] = int(item["total_eligible_targets"])
        item["non_null_predictions"] = int(item["non_null_predictions"])
        item["coverage_pct"] = round(float(item["coverage_pct"]), 4)
        for k in ("mae", "rmse", "r2"):
            item[k] = round(float(item[k]), 6) if item[k] is not None else None
        results.append(item)
    return results


def _atomic_write_csv(path: Path, fieldnames: tuple[str, ...], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with open(tmp_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: ("" if r[k] is None else r[k]) for k in fieldnames})
    os.replace(tmp_path, path)


def _select_best_baselines(metrics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for m in metrics:
        key = (m["protocol"], m["split"], m["lead_hours_nominal"], m["station_id"], m["parameter_name"])
        grouped.setdefault(key, []).append(m)

    best_list: list[dict[str, Any]] = []
    for key in sorted(grouped):
        candidates = [c for c in grouped[key] if c["rmse"] is not None]
        if not candidates:
            continue
        winner = min(candidates, key=lambda c: (c["rmse"], c["mae"]))
        best_list.append(
            {
                "protocol": key[0],
                "split": key[1],
                "lead_hours_nominal": key[2],
                "station_id": key[3],
                "parameter_name": key[4],
                "best_baseline": winner["baseline_name"],
                "rmse": winner["rmse"],
                "mae": winner["mae"],
                "r2": winner["r2"],
                "coverage_pct": winner["coverage_pct"],
            }
        )
    return best_list


def run_baseline_evaluation(
    splits_dir: Path = SPLITS_OUTPUT_DIR,
    output_dir: Path = BASELINE_RESULTS_DIR,
) -> dict[str, Any]:
    """Fit climatology on train splits only and evaluate all 4 baselines on val and test."""
    con = duckdb.connect()
    try:
        all_metrics: list[dict[str, Any]] = []
        prediction_files: list[dict[str, Any]] = []

        for protocol in PROTOCOLS:
            for h in LEAD_HOURS_LIST:
                train_pq = splits_dir / protocol / f"lead_{h}h" / "train.parquet"
                clim_groups = fit_climatology(con, train_pq.as_posix(), table_name="climatology_lookup")

                for split_name in EVAL_SPLITS:
                    eval_pq = splits_dir / protocol / f"lead_{h}h" / f"{split_name}.parquet"
                    out_pq = output_dir / "predictions" / protocol / f"lead_{h}h" / f"{split_name}_predictions.parquet"
                    pred_sql = build_predictions_sql(
                        eval_source=eval_pq.as_posix(),
                        protocol=protocol,
                        split_name=split_name,
                        climatology_table="climatology_lookup",
                    )
                    sha = atomic_duckdb_copy_parquet(con, pred_sql, out_pq)
                    row_count = int(
                        con.execute(f"SELECT COUNT(*) FROM read_parquet('{out_pq.as_posix()}')").fetchone()[0]
                    )
                    prediction_files.append(
                        {
                            "protocol": protocol,
                            "lead_hours_nominal": h,
                            "split": split_name,
                            "output_path": out_pq.as_posix(),
                            "sha256": sha,
                            "total_prediction_rows": row_count,
                            "climatology_groups_fitted": clim_groups,
                        }
                    )
                    all_metrics.extend(compute_metrics(con, out_pq.as_posix(), source_is_parquet=True))

        metrics_csv_path = output_dir / "baseline_metrics.csv"
        _atomic_write_csv(metrics_csv_path, METRIC_COLUMNS, all_metrics)

        best_baselines = _select_best_baselines(all_metrics)
        manifest: dict[str, Any] = {
            "baselines": list(BASELINE_NAMES),
            "eligibility_filter": "is_training_target_valid = TRUE AND is_primary_training_eligible = TRUE",
            "climatology_grouping": ["station_id", "parameter_name", "season_code", "hour_ist"],
            "climatology_fit_split": "train_only",
            "icon_2026_test_limitation": "ICON Global 2026 test split contains site_5399 only (site_5102 ended 2025-09-01, site_5106 ended 2025-08-30).",
            "metrics_csv_path": metrics_csv_path.as_posix(),
            "metrics_row_count": len(all_metrics),
            "prediction_files": prediction_files,
            "best_baselines": best_baselines,
        }
        atomic_write_json(output_dir / "baseline_manifest.json", manifest)
        return manifest
    finally:
        con.close()


if __name__ == "__main__":
    m = run_baseline_evaluation()
    print(f"Saved {m['metrics_row_count']} metric rows across {len(m['prediction_files'])} prediction files.")
    for b in m["best_baselines"]:
        print(
            f"  {b['protocol']} | {b['split']:4s} | {b['lead_hours_nominal']}h | "
            f"{b['station_id']} | {b['parameter_name']:5s} -> {b['best_baseline']} "
            f"(RMSE={b['rmse']}, MAE={b['mae']}, R2={b['r2']}, cov={b['coverage_pct']}%)"
        )
