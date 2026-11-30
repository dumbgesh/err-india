from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Sequence

import duckdb
import numpy as np

FEATURE_MANIFEST_PATH = Path("data/processed/model_features/feature_manifest.json")

FORBIDDEN_PREDICTOR_COLS: frozenset[str] = frozenset(
    {
        "aq_value",
        "qa_category",
        "qa_reason",
        "is_training_target_valid",
        "is_primary_training_eligible",
        "valid_timestamp_ist",
        "origin_timestamp_nominal_ist",
        "weather_model",
        "weather_source",
        "lead_hours_nominal",
        "weather_matched",
        "grid_id",
        "grid_lat",
        "grid_lon",
        "parameter_name",
    }
)


def load_declared_feature_cols(manifest_path: Path = FEATURE_MANIFEST_PATH) -> list[str]:
    """Load the 39 declared feature columns from feature_manifest.json and guard against leakage."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    feature_cols: list[str] = list(manifest["column_roles"]["feature_cols"])
    overlap = FORBIDDEN_PREDICTOR_COLS.intersection(feature_cols)
    if overlap:
        raise ValueError(f"Forbidden leakage/metadata columns found in feature_cols: {sorted(overlap)}")
    if len(feature_cols) != 39:
        raise ValueError(f"Expected 39 declared feature columns, got {len(feature_cols)}")
    return feature_cols


def fit_station_mapping(train_stations: Sequence[str]) -> dict[str, int]:
    """Fit a deterministic station_id -> integer mapping using training data only."""
    unique_stations = sorted({str(s) for s in train_stations if s is not None})
    if not unique_stations:
        raise ValueError("Cannot fit station mapping on empty training stations.")
    return {station: idx for idx, station in enumerate(unique_stations)}


def encode_stations(stations: Sequence[str], station_mapping: dict[str, int]) -> np.ndarray:
    """Encode station_id values to float64 codes; fail clearly on unknown stations."""
    unknown = sorted({str(s) for s in stations if str(s) not in station_mapping})
    if unknown:
        raise ValueError(f"Unknown station_id(s) not seen in training data: {unknown}")
    return np.array([float(station_mapping[str(s)]) for s in stations], dtype=np.float64)


def _to_float64_nan(arr: Any) -> np.ndarray:
    """Convert a DuckDB numpy column (including MaskedArray or object) to float64 with NaN."""
    if isinstance(arr, np.ma.MaskedArray):
        out = arr.data.astype(np.float64, copy=True)
        out[np.ma.getmaskarray(arr)] = np.nan
        return out
    if getattr(arr, "dtype", None) == object:
        return np.array([np.nan if v is None else float(v) for v in arr], dtype=np.float64)
    return np.asarray(arr, dtype=np.float64)


def build_feature_matrix(
    col_dict: dict[str, np.ndarray],
    feature_cols: Sequence[str],
    station_mapping: dict[str, int],
) -> tuple[np.ndarray, int]:
    """Build float64 feature matrix (39 numeric features + encoded station_id) preserving NaNs."""
    overlap = FORBIDDEN_PREDICTOR_COLS.intersection(feature_cols)
    if overlap:
        raise ValueError(f"Forbidden leakage/metadata columns passed as predictors: {sorted(overlap)}")

    arrays = [_to_float64_nan(col_dict[col]) for col in feature_cols]
    station_codes = encode_stations(col_dict["station_id"].tolist(), station_mapping)
    arrays.append(station_codes)
    X = np.column_stack(arrays)
    station_col_idx = len(feature_cols)
    return X, station_col_idx


def fetch_split_columns(
    con: duckdb.DuckDBPyConnection,
    parquet_path: Path,
    parameter_name: str,
    feature_cols: Sequence[str],
    eligible_only: bool,
) -> dict[str, np.ndarray]:
    """Fetch metadata, target, QA, and feature columns for one pollutant from a split Parquet."""
    meta_cols = [
        "weather_model",
        "station_id",
        "parameter_name",
        "valid_timestamp_ist",
        "origin_timestamp_nominal_ist",
        "lead_hours_nominal",
        "aq_value",
        "is_training_target_valid",
        "is_primary_training_eligible",
    ]
    select_cols = ", ".join(meta_cols + list(feature_cols))
    where_clause = "WHERE parameter_name = ?"
    if eligible_only:
        where_clause += (
            " AND is_training_target_valid = TRUE"
            " AND is_primary_training_eligible = TRUE"
            " AND aq_value IS NOT NULL"
        )
    sql = (
        f"SELECT {select_cols} "
        f"FROM read_parquet('{parquet_path.as_posix()}') "
        f"{where_clause} "
        "ORDER BY station_id, valid_timestamp_ist"
    )
    return con.execute(sql, [parameter_name]).fetchnumpy()


def compute_regression_metrics(
    y_true: np.ndarray,
    y_pred: np.ndarray,
) -> dict[str, Any]:
    """Compute MAE, RMSE, R^2, eligible count, non-null count, and coverage % safely."""
    total_eligible = int(len(y_true))
    valid_mask = (~np.isnan(y_true)) & (~np.isnan(y_pred))
    non_null = int(np.sum(valid_mask))
    coverage_pct = round(100.0 * non_null / total_eligible, 4) if total_eligible > 0 else 0.0

    if non_null == 0:
        return {
            "total_eligible_targets": total_eligible,
            "non_null_predictions": 0,
            "coverage_pct": coverage_pct,
            "mae": None,
            "rmse": None,
            "r2": None,
        }

    yt = y_true[valid_mask]
    yp = y_pred[valid_mask]
    err = yt - yp
    mae = round(float(np.mean(np.abs(err))), 6)
    rmse = round(float(np.sqrt(np.mean(err ** 2))), 6)

    ss_res = float(np.sum(err ** 2))
    ss_tot = float(np.sum((yt - np.mean(yt)) ** 2))
    if non_null < 2 or ss_tot == 0.0:
        r2 = None
    else:
        r2 = round(1.0 - (ss_res / ss_tot), 6)

    return {
        "total_eligible_targets": total_eligible,
        "non_null_predictions": non_null,
        "coverage_pct": coverage_pct,
        "mae": mae,
        "rmse": rmse,
        "r2": r2,
    }


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()
