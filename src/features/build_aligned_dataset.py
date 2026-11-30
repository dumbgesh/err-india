import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import duckdb


AQ_PARQUET_PATH = Path("data/processed/measurement_quality/filtered_measurements_2019_2026.parquet")
FLATLINE_CSV_PATH = Path("data/processed/measurement_quality/flatline_summary.csv")
ANOMALY_FLAGS_CSV_PATH = Path("data/processed/measurement_quality/anomaly_flags.csv")
MEASUREMENT_SUMMARY_CSV_PATH = Path("data/processed/measurement_quality/measurement_summary.csv")

ERA5_MAP_CSV = Path("data/raw/weather_historical/era5/station_grid_mapping.csv")
ERA5_PARQUET_GLOB = Path("data/raw/weather_historical/era5/*/*.parquet")

ICON_MAP_CSV = Path("data/raw/weather_forecasts_archive/icon_global/station_grid_mapping.csv")
ICON_PARQUET_GLOB = Path("data/raw/weather_forecasts_archive/icon_global/*/*.parquet")

OUTPUT_BASE_DIR = Path("data/processed/aligned_features")
AQ_EXPORT_CUTOFF_IST = "2026-11-24 12:24:03"
ICON_START_IST = "2024-01-01 00:00:00"
LEAD_HOURS_LIST = [24, 48, 72]


def compute_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_json(path: Path, payload: Any) -> None:
    """Atomically write formatted JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            encoding="utf-8",
            newline="",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(json.dumps(payload, indent=2) + "\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_duckdb_copy_parquet(con: duckdb.DuckDBPyConnection, select_sql: str, target_path: Path) -> str:
    """Execute COPY (select_sql) TO tmp Parquet and atomically replace target_path."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_pq = target_path.with_name(f".{target_path.name}.{os.getpid()}.tmp")
    try:
        con.execute(f"COPY ({select_sql}) TO '{tmp_pq.as_posix()}' (FORMAT PARQUET);")
        os.replace(tmp_pq, target_path)
        return compute_sha256(target_path)
    finally:
        if tmp_pq.exists():
            tmp_pq.unlink(missing_ok=True)


def create_qa_enriched_aq_view(
    con: duckdb.DuckDBPyConnection,
    aq_parquet: Path = AQ_PARQUET_PATH,
    flatline_csv: Path = FLATLINE_CSV_PATH,
    anomaly_flags_csv: Path = ANOMALY_FLAGS_CSV_PATH,
    measurement_summary_csv: Path = MEASUREMENT_SUMMARY_CSV_PATH,
    aq_cutoff_ist: str = AQ_EXPORT_CUTOFF_IST,
) -> None:
    """
    Create temporary DuckDB view `aq_with_qa` applying qa_policy.json non-destructively:
    - confirmed_invalid: value < 0 or null timestamp/value
    - strongly_suspicious: >= 6h flatlines from flatline_summary.csv or site_5106 PM10 == 985.0 (May-Aug 2022)
    - requires_further_investigation: exact 0.0, >3.0xIQR from measurement_summary.csv, or anomaly_flags.csv flags
    - plausible_environmental_event: all remaining eligible observations
    """
    con.execute(
        f"""
        CREATE OR REPLACE TEMP VIEW aq_with_qa AS
        WITH base_aq AS (
            SELECT
                station_id,
                parameter_name,
                collected_at AS valid_timestamp_ist,
                value AS aq_value
            FROM read_parquet('{aq_parquet.as_posix()}')
            WHERE collected_at <= TIMESTAMP '{aq_cutoff_ist}'
        ),
        long_flatlines AS (
            SELECT
                station_id,
                pollutant AS parameter_name,
                CAST(start_timestamp AS TIMESTAMP) AS start_ts,
                CAST(end_timestamp AS TIMESTAMP) AS end_ts,
                MAX(run_length) AS max_run_len
            FROM read_csv_auto('{flatline_csv.as_posix()}')
            WHERE run_length >= 6
            GROUP BY station_id, pollutant, start_timestamp, end_timestamp
        ),
        flagged_points AS (
            SELECT
                station_id,
                pollutant AS parameter_name,
                CAST(timestamp AS TIMESTAMP) AS flag_ts,
                STRING_AGG(DISTINCT flag_type, ';') AS flag_types
            FROM read_csv_auto('{anomaly_flags_csv.as_posix()}')
            GROUP BY station_id, pollutant, timestamp
        ),
        iqr_fences AS (
            SELECT
                station_id,
                pollutant AS parameter_name,
                iqr_3_0_upper_fence
            FROM read_csv_auto('{measurement_summary_csv.as_posix()}')
        ),
        classified AS (
            SELECT
                a.station_id,
                a.parameter_name,
                a.valid_timestamp_ist,
                a.aq_value,
                EXISTS (
                    SELECT 1 FROM long_flatlines f
                    WHERE f.station_id = a.station_id
                      AND f.parameter_name = a.parameter_name
                      AND a.valid_timestamp_ist BETWEEN f.start_ts AND f.end_ts
                ) AS is_long_flatline,
                (
                    a.station_id = 'site_5106'
                    AND a.parameter_name = 'PM10'
                    AND a.aq_value = 985.0
                    AND a.valid_timestamp_ist >= TIMESTAMP '2022-05-01 00:00:00'
                    AND a.valid_timestamp_ist < TIMESTAMP '2022-09-01 00:00:00'
                ) AS is_985_saturation,
                fp.flag_types,
                (a.aq_value > iqr.iqr_3_0_upper_fence) AS is_above_iqr3
            FROM base_aq a
            LEFT JOIN flagged_points fp
              ON a.station_id = fp.station_id
             AND a.parameter_name = fp.parameter_name
             AND a.valid_timestamp_ist = fp.flag_ts
            LEFT JOIN iqr_fences iqr
              ON a.station_id = iqr.station_id
             AND a.parameter_name = iqr.parameter_name
        )
        SELECT
            station_id,
            parameter_name,
            valid_timestamp_ist,
            aq_value,
            CASE
                WHEN valid_timestamp_ist IS NULL OR aq_value IS NULL OR aq_value < 0
                    THEN 'confirmed_invalid'
                WHEN is_long_flatline OR is_985_saturation
                    THEN 'strongly_suspicious'
                WHEN aq_value = 0.0 OR flag_types IS NOT NULL OR is_above_iqr3
                    THEN 'requires_further_investigation'
                ELSE 'plausible_environmental_event'
            END AS qa_category,
            CASE
                WHEN valid_timestamp_ist IS NULL OR aq_value IS NULL OR aq_value < 0
                    THEN 'null_or_negative_value'
                WHEN is_985_saturation AND is_long_flatline
                    THEN 'site_5106_pm10_985_saturation_and_flatline_ge6h'
                WHEN is_985_saturation
                    THEN 'site_5106_pm10_985_saturation'
                WHEN is_long_flatline
                    THEN 'flatline_run_ge6h'
                WHEN aq_value = 0.0
                    THEN 'exact_zero_reading'
                WHEN flag_types IS NOT NULL AND is_above_iqr3
                    THEN flag_types || ';above_iqr_3_0'
                WHEN flag_types IS NOT NULL
                    THEN flag_types
                WHEN is_above_iqr3
                    THEN 'above_iqr_3_0'
                ELSE 'passed_qa_screening'
            END AS qa_reason,
            CASE
                WHEN valid_timestamp_ist IS NULL OR aq_value IS NULL OR aq_value < 0
                    THEN FALSE
                WHEN is_long_flatline OR is_985_saturation
                    THEN FALSE
                ELSE TRUE
            END AS is_training_target_valid,
            CASE
                WHEN valid_timestamp_ist IS NULL OR aq_value IS NULL OR aq_value < 0
                    THEN FALSE
                WHEN is_long_flatline OR is_985_saturation
                    THEN FALSE
                WHEN aq_value = 0.0 OR flag_types IS NOT NULL OR is_above_iqr3
                    THEN FALSE
                ELSE TRUE
            END AS is_primary_training_eligible
        FROM classified
        """
    )


def build_era5_alignment(
    con: duckdb.DuckDBPyConnection,
    era5_map_csv: Path,
    era5_parquet_glob: Path,
    out_path: Path,
) -> dict[str, Any]:
    """Build historical AQ + ERA5 aligned Parquet and return validation stats."""
    select_sql = f"""
        SELECT
            a.station_id,
            a.parameter_name,
            a.valid_timestamp_ist,
            a.aq_value,
            a.qa_category,
            a.qa_reason,
            a.is_training_target_valid,
            a.is_primary_training_eligible,
            m.grid_id,
            w.grid_lat,
            w.grid_lon,
            (w.timestamp_ist IS NOT NULL) AS weather_matched,
            w.temperature_2m,
            w.relative_humidity_2m,
            w.wind_speed_10m,
            w.wind_direction_10m,
            w.precipitation,
            w.surface_pressure,
            w.cloud_cover,
            w.model AS weather_model,
            w.source AS weather_source
        FROM aq_with_qa a
        LEFT JOIN read_csv_auto('{era5_map_csv.as_posix()}') m
          ON a.station_id = m.station_id
        LEFT JOIN read_parquet('{era5_parquet_glob.as_posix()}') w
          ON m.grid_id = w.grid_id
         AND a.valid_timestamp_ist = w.timestamp_ist
        ORDER BY a.station_id, a.parameter_name, a.valid_timestamp_ist
    """
    sha = atomic_duckdb_copy_parquet(con, select_sql, out_path)

    src_cnt = con.execute("SELECT COUNT(*) FROM aq_with_qa").fetchone()[0]
    stats = con.execute(
        f"""
        SELECT
            COUNT(*) AS out_rows,
            COUNT(DISTINCT (station_id, parameter_name, valid_timestamp_ist)) AS uniq_keys,
            COUNT(*) FILTER (WHERE weather_matched) AS matched_rows,
            COUNT(*) FILTER (WHERE weather_matched AND temperature_2m IS NULL) AS null_weather_rows,
            LIST(DISTINCT weather_model) FILTER (WHERE weather_model IS NOT NULL) AS models
        FROM read_parquet('{out_path.as_posix()}')
        """
    ).fetchone()

    qa_counts = con.execute(
        f"""
        SELECT qa_category, COUNT(*)
        FROM read_parquet('{out_path.as_posix()}')
        GROUP BY qa_category ORDER BY qa_category
        """
    ).fetchall()

    return {
        "output_path": out_path.as_posix(),
        "sha256": sha,
        "source_aq_rows": int(src_cnt),
        "output_rows": int(stats[0]),
        "unique_keys": int(stats[1]),
        "weather_matched_rows": int(stats[2]),
        "matched_with_null_weather": int(stats[3]),
        "weather_models": stats[4],
        "qa_category_counts": {r[0]: int(r[1]) for r in qa_counts},
    }


def build_icon_backtest_alignment(
    con: duckdb.DuckDBPyConnection,
    lead_hours: int,
    icon_map_csv: Path,
    icon_parquet_glob: Path,
    out_path: Path,
    icon_start_ist: str = ICON_START_IST,
) -> dict[str, Any]:
    """Build independent ICON Global backtesting dataset for one nominal lead horizon."""
    select_sql = f"""
        WITH aq_target AS (
            SELECT * FROM aq_with_qa
            WHERE valid_timestamp_ist >= TIMESTAMP '{icon_start_ist}'
        )
        SELECT
            a.station_id,
            a.parameter_name,
            a.valid_timestamp_ist,
            CAST({lead_hours} AS INTEGER) AS lead_hours_nominal,
            w.lead_offset_tag,
            a.valid_timestamp_ist - INTERVAL '{lead_hours} hours' AS origin_timestamp_nominal_ist,
            orig.aq_value AS origin_aq_value,
            orig.qa_category AS origin_qa_category,
            a.aq_value,
            a.qa_category,
            a.qa_reason,
            a.is_training_target_valid,
            a.is_primary_training_eligible,
            m.grid_id,
            w.grid_lat,
            w.grid_lon,
            (w.valid_timestamp_ist IS NOT NULL) AS weather_matched,
            w.temperature_2m,
            w.relative_humidity_2m,
            w.wind_speed_10m,
            w.wind_direction_10m,
            w.precipitation,
            w.surface_pressure,
            w.cloud_cover,
            w.model AS weather_model,
            w.source AS weather_source
        FROM aq_target a
        LEFT JOIN read_csv_auto('{icon_map_csv.as_posix()}') m
          ON a.station_id = m.station_id
        LEFT JOIN read_parquet('{icon_parquet_glob.as_posix()}') w
          ON m.grid_id = w.grid_id
         AND a.valid_timestamp_ist = w.valid_timestamp_ist
         AND w.lead_hours_nominal = {lead_hours}
        LEFT JOIN aq_with_qa orig
          ON orig.station_id = a.station_id
         AND orig.parameter_name = a.parameter_name
         AND orig.valid_timestamp_ist = a.valid_timestamp_ist - INTERVAL '{lead_hours} hours'
        ORDER BY a.station_id, a.parameter_name, a.valid_timestamp_ist
    """
    sha = atomic_duckdb_copy_parquet(con, select_sql, out_path)

    src_cnt = con.execute(
        f"SELECT COUNT(*) FROM aq_with_qa WHERE valid_timestamp_ist >= TIMESTAMP '{icon_start_ist}'"
    ).fetchone()[0]
    stats = con.execute(
        f"""
        SELECT
            COUNT(*) AS out_rows,
            COUNT(DISTINCT (station_id, parameter_name, valid_timestamp_ist)) AS uniq_keys,
            COUNT(*) FILTER (WHERE weather_matched) AS matched_rows,
            COUNT(*) FILTER (WHERE weather_matched AND temperature_2m IS NULL) AS null_temp_rows,
            COUNT(*) FILTER (WHERE origin_aq_value IS NOT NULL) AS origin_aq_matched,
            LIST(DISTINCT weather_model) FILTER (WHERE weather_model IS NOT NULL) AS models,
            LIST(DISTINCT lead_hours_nominal) AS leads
        FROM read_parquet('{out_path.as_posix()}')
        """
    ).fetchone()

    return {
        "lead_hours_nominal": lead_hours,
        "output_path": out_path.as_posix(),
        "sha256": sha,
        "source_aq_rows_2024_plus": int(src_cnt),
        "output_rows": int(stats[0]),
        "unique_keys": int(stats[1]),
        "weather_matched_rows": int(stats[2]),
        "matched_with_null_temperature": int(stats[3]),
        "origin_aq_matched_rows": int(stats[4]),
        "weather_models": stats[5],
        "lead_hours_present": stats[6],
    }


def run_alignment(
    aq_parquet: Path = AQ_PARQUET_PATH,
    flatline_csv: Path = FLATLINE_CSV_PATH,
    anomaly_flags_csv: Path = ANOMALY_FLAGS_CSV_PATH,
    measurement_summary_csv: Path = MEASUREMENT_SUMMARY_CSV_PATH,
    era5_map_csv: Path = ERA5_MAP_CSV,
    era5_parquet_glob: Path = ERA5_PARQUET_GLOB,
    icon_map_csv: Path = ICON_MAP_CSV,
    icon_parquet_glob: Path = ICON_PARQUET_GLOB,
    output_base_dir: Path = OUTPUT_BASE_DIR,
) -> dict[str, Any]:
    """Execute full AQ-weather alignment for ERA5 and ICON Global (24h, 48h, 72h)."""
    con = duckdb.connect()
    try:
        create_qa_enriched_aq_view(
            con,
            aq_parquet=aq_parquet,
            flatline_csv=flatline_csv,
            anomaly_flags_csv=anomaly_flags_csv,
            measurement_summary_csv=measurement_summary_csv,
        )

        era5_stats = build_era5_alignment(
            con,
            era5_map_csv=era5_map_csv,
            era5_parquet_glob=era5_parquet_glob,
            out_path=output_base_dir / "era5_historical" / "aligned_era5_2019_2026.parquet",
        )

        icon_stats: list[dict[str, Any]] = []
        for lead_h in LEAD_HOURS_LIST:
            st = build_icon_backtest_alignment(
                con,
                lead_hours=lead_h,
                icon_map_csv=icon_map_csv,
                icon_parquet_glob=icon_parquet_glob,
                out_path=output_base_dir / "icon_global_backtest" / f"aligned_icon_lead_{lead_h}h.parquet",
            )
            icon_stats.append(st)

        manifest = {
            "aq_export_cutoff_ist": AQ_EXPORT_CUTOFF_IST,
            "icon_backtest_start_ist": ICON_START_IST,
            "era5_historical": era5_stats,
            "icon_global_backtest": icon_stats,
        }
        atomic_write_json(output_base_dir / "alignment_manifest.json", manifest)
        return manifest
    finally:
        con.close()


if __name__ == "__main__":
    result = run_alignment()
    print("=== ERA5 HISTORICAL ALIGNMENT ===")
    print(json.dumps(result["era5_historical"], indent=2))
    print("\n=== ICON GLOBAL BACKTEST ALIGNMENT ===")
    print(json.dumps(result["icon_global_backtest"], indent=2))
