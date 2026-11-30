import json
from pathlib import Path
from typing import Any

import duckdb

try:
    from src.features.air_quality import AQ_FEATURE_COLS, build_aq_origin_features_cte
    from src.features.build_aligned_dataset import (
        ERA5_MAP_CSV,
        ERA5_PARQUET_GLOB,
        ICON_MAP_CSV,
        ICON_PARQUET_GLOB,
        LEAD_HOURS_LIST,
        atomic_duckdb_copy_parquet,
        atomic_write_json,
    )
    from src.features.temporal import TEMPORAL_FEATURE_COLS, temporal_select_sql
    from src.features.weather import WEATHER_FEATURE_COLS, build_weather_features_cte
except ImportError:
    from air_quality import AQ_FEATURE_COLS, build_aq_origin_features_cte
    from build_aligned_dataset import (
        ERA5_MAP_CSV,
        ERA5_PARQUET_GLOB,
        ICON_MAP_CSV,
        ICON_PARQUET_GLOB,
        LEAD_HOURS_LIST,
        atomic_duckdb_copy_parquet,
        atomic_write_json,
    )
    from temporal import TEMPORAL_FEATURE_COLS, temporal_select_sql
    from weather import WEATHER_FEATURE_COLS, build_weather_features_cte


ALIGNED_ERA5_PATH = Path("data/processed/aligned_features/era5_historical/aligned_era5_2019_2026.parquet")
ALIGNED_ICON_DIR = Path("data/processed/aligned_features/icon_global_backtest")
OUTPUT_BASE_DIR = Path("data/processed/model_features")

METADATA_COLS = [
    "station_id",
    "parameter_name",
    "valid_timestamp_ist",
    "origin_timestamp_nominal_ist",
    "lead_hours_nominal",
    "grid_id",
    "grid_lat",
    "grid_lon",
    "weather_model",
    "weather_source",
    "weather_matched",
]
TARGET_COLS = ["aq_value"]
QA_COLS = [
    "qa_category",
    "qa_reason",
    "is_training_target_valid",
    "is_primary_training_eligible",
]
FEATURE_COLS = TEMPORAL_FEATURE_COLS + AQ_FEATURE_COLS + WEATHER_FEATURE_COLS


def _summarize_feature_parquet(con: duckdb.DuckDBPyConnection, pq_path: Path, lead_hours: int, sha: str) -> dict[str, Any]:
    """Compute row counts, unique keys, and per-feature null rates for manifest."""
    total, uniq = con.execute(
        f"""
        SELECT COUNT(*), COUNT(DISTINCT (station_id, parameter_name, valid_timestamp_ist))
        FROM read_parquet('{pq_path.as_posix()}')
        """
    ).fetchone()
    null_rates: dict[str, float] = {}
    for col in FEATURE_COLS:
        nc = con.execute(
            f"SELECT COUNT(*) FILTER (WHERE {col} IS NULL) FROM read_parquet('{pq_path.as_posix()}')"
        ).fetchone()[0]
        null_rates[col] = round(nc * 100.0 / total, 2) if total else 0.0

    return {
        "lead_hours_nominal": lead_hours,
        "output_path": pq_path.as_posix(),
        "sha256": sha,
        "rows": int(total),
        "unique_keys": int(uniq),
        "feature_null_rates_pct": null_rates,
    }


def build_era5_feature_dataset(
    con: duckdb.DuckDBPyConnection,
    aligned_era5_path: Path,
    era5_map_csv: Path,
    era5_parquet_glob: Path,
    lead_hours: int,
    out_path: Path,
) -> dict[str, Any]:
    """
    Build ERA5 historical feature dataset for horizon H.
    ERA5 weather predictors are joined strictly at origin_timestamp_nominal_ist (t - H),
    never at valid_timestamp_ist (t).
    """
    con.execute(
        f"CREATE OR REPLACE TEMP VIEW src_era5_aq AS SELECT * FROM read_parquet('{aligned_era5_path.as_posix()}')"
    )
    con.execute(
        f"CREATE OR REPLACE TEMP VIEW src_era5_weather AS SELECT * FROM read_parquet('{era5_parquet_glob.as_posix()}')"
    )

    aq_cte = build_aq_origin_features_cte("src_era5_aq", lead_hours)
    w_cte = build_weather_features_cte("src_era5_weather", ts_col="timestamp_ist", include_lead=False)
    temp_sql = temporal_select_sql("a.valid_timestamp_ist")
    weather_cols_sql = ",\n            ".join(f"w.{c}" for c in WEATHER_FEATURE_COLS)
    aq_cols_sql = ",\n            ".join(f"a.{c}" for c in AQ_FEATURE_COLS)

    select_sql = f"""
        WITH {aq_cte},
        {w_cte}
        SELECT
            a.station_id,
            a.parameter_name,
            a.valid_timestamp_ist,
            a.origin_timestamp_nominal_ist,
            CAST({lead_hours} AS INTEGER) AS lead_hours_nominal,
            m.grid_id,
            w.grid_lat,
            w.grid_lon,
            w.weather_model,
            w.weather_source,
            (w.weather_ts_ist IS NOT NULL) AS weather_matched,
            a.aq_value,
            a.qa_category,
            a.qa_reason,
            a.is_training_target_valid,
            a.is_primary_training_eligible,
            {temp_sql},
            {aq_cols_sql},
            {weather_cols_sql}
        FROM aq_with_origin_features a
        LEFT JOIN read_csv_auto('{era5_map_csv.as_posix()}') m
          ON a.station_id = m.station_id
        LEFT JOIN weather_with_dynamics w
          ON m.grid_id = w.grid_id
         AND a.origin_timestamp_nominal_ist = w.weather_ts_ist
        ORDER BY a.station_id, a.parameter_name, a.valid_timestamp_ist
    """
    sha = atomic_duckdb_copy_parquet(con, select_sql, out_path)
    return _summarize_feature_parquet(con, out_path, lead_hours, sha)


def build_icon_feature_dataset(
    con: duckdb.DuckDBPyConnection,
    aligned_icon_path: Path,
    icon_map_csv: Path,
    icon_parquet_glob: Path,
    lead_hours: int,
    out_path: Path,
) -> dict[str, Any]:
    """
    Build ICON Global backtesting feature dataset for horizon H.
    ICON weather predictors use only the archived forecast for valid_timestamp_ist at lead_hours_nominal = H.
    """
    con.execute(
        f"CREATE OR REPLACE TEMP VIEW src_icon_aq AS SELECT * FROM read_parquet('{aligned_icon_path.as_posix()}')"
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP VIEW src_icon_weather AS
        SELECT * FROM read_parquet('{icon_parquet_glob.as_posix()}')
        WHERE lead_hours_nominal = {lead_hours}
        """
    )

    aq_cte = build_aq_origin_features_cte("src_icon_aq", lead_hours)
    w_cte = build_weather_features_cte("src_icon_weather", ts_col="valid_timestamp_ist", include_lead=True)
    temp_sql = temporal_select_sql("a.valid_timestamp_ist")
    weather_cols_sql = ",\n            ".join(f"w.{c}" for c in WEATHER_FEATURE_COLS)
    aq_cols_sql = ",\n            ".join(f"a.{c}" for c in AQ_FEATURE_COLS)

    select_sql = f"""
        WITH {aq_cte},
        {w_cte}
        SELECT
            a.station_id,
            a.parameter_name,
            a.valid_timestamp_ist,
            a.origin_timestamp_nominal_ist,
            CAST({lead_hours} AS INTEGER) AS lead_hours_nominal,
            m.grid_id,
            w.grid_lat,
            w.grid_lon,
            w.weather_model,
            w.weather_source,
            (w.weather_ts_ist IS NOT NULL) AS weather_matched,
            a.aq_value,
            a.qa_category,
            a.qa_reason,
            a.is_training_target_valid,
            a.is_primary_training_eligible,
            {temp_sql},
            {aq_cols_sql},
            {weather_cols_sql}
        FROM aq_with_origin_features a
        LEFT JOIN read_csv_auto('{icon_map_csv.as_posix()}') m
          ON a.station_id = m.station_id
        LEFT JOIN weather_with_dynamics w
          ON m.grid_id = w.grid_id
         AND a.valid_timestamp_ist = w.weather_ts_ist
         AND w.lead_hours_nominal = {lead_hours}
        ORDER BY a.station_id, a.parameter_name, a.valid_timestamp_ist
    """
    sha = atomic_duckdb_copy_parquet(con, select_sql, out_path)
    return _summarize_feature_parquet(con, out_path, lead_hours, sha)


def run_feature_pipeline(
    aligned_era5_path: Path = ALIGNED_ERA5_PATH,
    aligned_icon_dir: Path = ALIGNED_ICON_DIR,
    era5_map_csv: Path = ERA5_MAP_CSV,
    era5_parquet_glob: Path = ERA5_PARQUET_GLOB,
    icon_map_csv: Path = ICON_MAP_CSV,
    icon_parquet_glob: Path = ICON_PARQUET_GLOB,
    output_base_dir: Path = OUTPUT_BASE_DIR,
) -> dict[str, Any]:
    """Build all 6 separated feature datasets and feature_manifest.json."""
    assert not set(TARGET_COLS) & set(FEATURE_COLS), "Target column leaked into FEATURE_COLS"
    assert not set(QA_COLS) & set(FEATURE_COLS), "QA column leaked into FEATURE_COLS"

    con = duckdb.connect()
    try:
        era5_reports: list[dict[str, Any]] = []
        icon_reports: list[dict[str, Any]] = []

        for h in LEAD_HOURS_LIST:
            era5_rep = build_era5_feature_dataset(
                con,
                aligned_era5_path=aligned_era5_path,
                era5_map_csv=era5_map_csv,
                era5_parquet_glob=era5_parquet_glob,
                lead_hours=h,
                out_path=output_base_dir / "era5_historical" / f"features_era5_lead_{h}h.parquet",
            )
            era5_reports.append(era5_rep)

            icon_rep = build_icon_feature_dataset(
                con,
                aligned_icon_path=aligned_icon_dir / f"aligned_icon_lead_{h}h.parquet",
                icon_map_csv=icon_map_csv,
                icon_parquet_glob=icon_parquet_glob,
                lead_hours=h,
                out_path=output_base_dir / "icon_global_backtest" / f"features_icon_lead_{h}h.parquet",
            )
            icon_reports.append(icon_rep)

        manifest = {
            "column_roles": {
                "metadata_cols": METADATA_COLS,
                "target_cols": TARGET_COLS,
                "qa_cols": QA_COLS,
                "feature_cols": FEATURE_COLS,
            },
            "era5_historical": era5_reports,
            "icon_global_backtest": icon_reports,
        }
        atomic_write_json(output_base_dir / "feature_manifest.json", manifest)
        return manifest
    finally:
        con.close()


if __name__ == "__main__":
    res = run_feature_pipeline()
    print("=== ERA5 FEATURE DATASETS ===")
    for r in res["era5_historical"]:
        print(f"  lead={r['lead_hours_nominal']}h: rows={r['rows']:,}, uniq={r['unique_keys']:,}, sha={r['sha256'][:12]}...")
    print("=== ICON GLOBAL FEATURE DATASETS ===")
    for r in res["icon_global_backtest"]:
        print(f"  lead={r['lead_hours_nominal']}h: rows={r['rows']:,}, uniq={r['unique_keys']:,}, sha={r['sha256'][:12]}...")
