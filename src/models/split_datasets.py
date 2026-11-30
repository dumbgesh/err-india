import json
from pathlib import Path
from typing import Any

import duckdb

try:
    from src.features.build_aligned_dataset import atomic_duckdb_copy_parquet, atomic_write_json
    from src.features.build_features import LEAD_HOURS_LIST, OUTPUT_BASE_DIR as FEATURES_DIR
except ImportError:
    from pathlib import Path as _P
    import sys as _sys

    _sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "features"))
    from build_aligned_dataset import atomic_duckdb_copy_parquet, atomic_write_json
    from build_features import LEAD_HOURS_LIST, OUTPUT_BASE_DIR as FEATURES_DIR


SPLITS_OUTPUT_DIR = Path("data/processed/model_splits")

PROTOCOLS = {
    "era5_historical": {
        "source_dir": FEATURES_DIR / "era5_historical",
        "filename_template": "features_era5_lead_{h}h.parquet",
        "splits": [
            ("train", "2019-06-03", "2023-12-31", "2019-06-03 00:00:00", "2024-01-01 00:00:00"),
            ("val", "2024-01-01", "2024-12-31", "2024-01-01 00:00:00", "2025-01-01 00:00:00"),
            ("test", "2025-01-01", "2026-11-08", "2025-01-01 00:00:00", "2026-11-09 00:00:00"),
        ],
    },
    "icon_global_backtest": {
        "source_dir": FEATURES_DIR / "icon_global_backtest",
        "filename_template": "features_icon_lead_{h}h.parquet",
        "splits": [
            ("train", "2024-01-01", "2024-12-31", "2024-01-01 00:00:00", "2025-01-01 00:00:00"),
            ("val", "2025-01-01", "2025-12-31", "2025-01-01 00:00:00", "2026-01-01 00:00:00"),
            ("test", "2026-01-01", "2026-11-08", "2026-01-01 00:00:00", "2026-11-09 00:00:00"),
        ],
    },
}


def _summarize_split(con: duckdb.DuckDBPyConnection, pq_path: Path, sha: str) -> dict[str, Any]:
    """Compute exact row, eligibility, station, and pollutant coverage for a split Parquet."""
    stats = con.execute(
        f"""
        SELECT
            COUNT(*) AS total_rows,
            COUNT(*) FILTER (WHERE is_training_target_valid AND is_primary_training_eligible) AS eligible_rows,
            COUNT(*) FILTER (WHERE NOT (is_training_target_valid AND is_primary_training_eligible)) AS ineligible_rows,
            MIN(valid_timestamp_ist) AS min_ts,
            MAX(valid_timestamp_ist) AS max_ts,
            LIST(DISTINCT station_id ORDER BY station_id) AS stations,
            LIST(DISTINCT parameter_name ORDER BY parameter_name) AS pollutants
        FROM read_parquet('{pq_path.as_posix()}')
        """
    ).fetchone()

    station_counts = con.execute(
        f"""
        SELECT station_id, COUNT(*),
               COUNT(*) FILTER (WHERE is_training_target_valid AND is_primary_training_eligible)
        FROM read_parquet('{pq_path.as_posix()}')
        GROUP BY station_id ORDER BY station_id
        """
    ).fetchall()

    return {
        "output_path": pq_path.as_posix(),
        "sha256": sha,
        "total_rows": int(stats[0]),
        "eligible_rows": int(stats[1]),
        "ineligible_rows": int(stats[2]),
        "min_timestamp_ist": str(stats[3]) if stats[3] else None,
        "max_timestamp_ist": str(stats[4]) if stats[4] else None,
        "stations": stats[5],
        "pollutants": stats[6],
        "station_breakdown": {
            r[0]: {"total": int(r[1]), "eligible": int(r[2])} for r in station_counts
        },
    }


def run_splitting(output_base_dir: Path = SPLITS_OUTPUT_DIR) -> dict[str, Any]:
    """Build chronological train/val/test Parquet splits for ERA5 and ICON Global."""
    con = duckdb.connect()
    try:
        manifest: dict[str, Any] = {
            "splitting_rule": "inclusive IST calendar boundaries on valid_timestamp_ist; no shuffling; all QA rows preserved",
            "protocols": {},
        }

        for proto_name, cfg in PROTOCOLS.items():
            proto_manifest: dict[str, Any] = {"horizons": {}}
            for h in LEAD_HOURS_LIST:
                src_path = cfg["source_dir"] / cfg["filename_template"].format(h=h)
                src_total = con.execute(
                    f"SELECT COUNT(*) FROM read_parquet('{src_path.as_posix()}')"
                ).fetchone()[0]

                horizon_splits: dict[str, Any] = {}
                sum_split_rows = 0

                for split_name, start_day, end_day, start_ts, end_excl_ts in cfg["splits"]:
                    out_path = output_base_dir / proto_name / f"lead_{h}h" / f"{split_name}.parquet"
                    select_sql = f"""
                        SELECT *
                        FROM read_parquet('{src_path.as_posix()}')
                        WHERE valid_timestamp_ist >= TIMESTAMP '{start_ts}'
                          AND valid_timestamp_ist < TIMESTAMP '{end_excl_ts}'
                        ORDER BY station_id, parameter_name, valid_timestamp_ist
                    """
                    sha = atomic_duckdb_copy_parquet(con, select_sql, out_path)
                    info = _summarize_split(con, out_path, sha)
                    info["start_date_inclusive"] = start_day
                    info["end_date_inclusive"] = end_day
                    horizon_splits[split_name] = info
                    sum_split_rows += info["total_rows"]

                if sum_split_rows != src_total:
                    raise ValueError(
                        f"Row accounting mismatch for {proto_name} lead={h}h: "
                        f"splits={sum_split_rows} != source={src_total}"
                    )

                proto_manifest["horizons"][f"{h}h"] = {
                    "source_path": src_path.as_posix(),
                    "source_rows": int(src_total),
                    "splits": horizon_splits,
                }
            manifest["protocols"][proto_name] = proto_manifest

        atomic_write_json(output_base_dir / "split_manifest.json", manifest)
        return manifest
    finally:
        con.close()


if __name__ == "__main__":
    m = run_splitting()
    for proto_name, pdata in m["protocols"].items():
        print(f"=== {proto_name.upper()} ===")
        for h_key, hdata in pdata["horizons"].items():
            parts = [
                f"{sname}={sinfo['total_rows']:,} (elig={sinfo['eligible_rows']:,}, stations={sinfo['stations']})"
                for sname, sinfo in hdata["splits"].items()
            ]
            print(f"  {h_key}: " + " | ".join(parts))
