import hashlib
import json
import math
import unittest
from pathlib import Path

import duckdb

from src.models.baselines import BASELINE_NAMES, build_predictions_sql, fit_climatology
from src.models.evaluate_baselines import BASELINE_RESULTS_DIR, compute_metrics


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class TestBaselinesUnit(unittest.TestCase):
    def _create_synthetic_tables(self, con: duckdb.DuckDBPyConnection) -> None:
        con.execute(
            """
            CREATE TEMP TABLE syn_train (
                weather_model VARCHAR,
                station_id VARCHAR,
                parameter_name VARCHAR,
                valid_timestamp_ist TIMESTAMP,
                origin_timestamp_nominal_ist TIMESTAMP,
                lead_hours_nominal INTEGER,
                season_code INTEGER,
                hour_ist INTEGER,
                aq_value DOUBLE,
                is_training_target_valid BOOLEAN,
                is_primary_training_eligible BOOLEAN,
                aq_origin_lag_0h DOUBLE,
                aq_roll_mean_24h DOUBLE,
                aq_roll_mean_168h DOUBLE
            );
            INSERT INTO syn_train VALUES
                -- Eligible group (site_A, PM2.5, season 1, hour 8): mean = (10 + 20) / 2 = 15.0
                ('era5', 'site_A', 'PM2.5', TIMESTAMP '2023-01-01 08:00:00', TIMESTAMP '2022-12-31 08:00:00', 24, 1, 8, 10.0, TRUE, TRUE, 11.0, 12.0, 13.0),
                ('era5', 'site_A', 'PM2.5', TIMESTAMP '2023-01-02 08:00:00', TIMESTAMP '2023-01-01 08:00:00', 24, 1, 8, 20.0, TRUE, TRUE, 14.0, 15.0, 16.0),
                -- Ineligible training row must NOT affect climatology (would pull mean up if included)
                ('era5', 'site_A', 'PM2.5', TIMESTAMP '2023-01-03 08:00:00', TIMESTAMP '2023-01-02 08:00:00', 24, 1, 8, 9999.0, FALSE, FALSE, 14.0, 15.0, 16.0);

            CREATE TEMP TABLE syn_eval (
                weather_model VARCHAR,
                station_id VARCHAR,
                parameter_name VARCHAR,
                valid_timestamp_ist TIMESTAMP,
                origin_timestamp_nominal_ist TIMESTAMP,
                lead_hours_nominal INTEGER,
                season_code INTEGER,
                hour_ist INTEGER,
                aq_value DOUBLE,
                is_training_target_valid BOOLEAN,
                is_primary_training_eligible BOOLEAN,
                aq_origin_lag_0h DOUBLE,
                aq_roll_mean_24h DOUBLE,
                aq_roll_mean_168h DOUBLE
            );
            INSERT INTO syn_eval VALUES
                -- Row 1: eligible, all predictions present
                ('era5', 'site_A', 'PM2.5', TIMESTAMP '2024-01-01 08:00:00', TIMESTAMP '2023-12-31 08:00:00', 24, 1, 8, 10.0, TRUE, TRUE, 12.0, 14.0, 11.0),
                -- Row 2: eligible, persistence=NULL, unseen climatology hour=9 -> clim=NULL
                ('era5', 'site_A', 'PM2.5', TIMESTAMP '2024-01-01 09:00:00', TIMESTAMP '2023-12-31 09:00:00', 24, 1, 9, 20.0, TRUE, TRUE, NULL, 18.0, NULL),
                -- Row 3: ineligible target -> must be excluded from metrics
                ('era5', 'site_A', 'PM2.5', TIMESTAMP '2024-01-02 08:00:00', TIMESTAMP '2024-01-01 08:00:00', 24, 1, 8, 500.0, TRUE, FALSE, 10.0, 10.0, 10.0),
                -- Row 4: constant target group (site_B, single observation -> n=1 -> R2 must be NULL)
                ('era5', 'site_B', 'PM10', TIMESTAMP '2024-01-01 08:00:00', TIMESTAMP '2023-12-31 08:00:00', 24, 1, 8, 50.0, TRUE, TRUE, 45.0, 48.0, 49.0),
                -- Row 5 & 6: constant target group (site_C, n=2 with identical aq_value=30.0 -> R2 must be NULL)
                ('era5', 'site_C', 'PM10', TIMESTAMP '2024-01-01 08:00:00', TIMESTAMP '2023-12-31 08:00:00', 24, 1, 8, 30.0, TRUE, TRUE, 28.0, 29.0, 31.0),
                ('era5', 'site_C', 'PM10', TIMESTAMP '2024-01-02 08:00:00', TIMESTAMP '2024-01-01 08:00:00', 24, 1, 8, 30.0, TRUE, TRUE, 32.0, 31.0, 29.0);
            """
        )

    def test_baselines_climatology_nulls_and_metrics(self) -> None:
        con = duckdb.connect()
        try:
            self._create_synthetic_tables(con)
            fit_climatology(con, "syn_train", table_name="clim_tbl", source_is_parquet=False)

            pred_sql = build_predictions_sql(
                eval_source="syn_eval",
                protocol="era5_historical",
                split_name="val",
                climatology_table="clim_tbl",
                source_is_parquet=False,
            )
            con.execute(f"CREATE TEMP TABLE syn_preds AS {pred_sql}")

            # 1. Persistence & rolling mean correctness + NULL preservation
            rows = con.execute(
                """
                SELECT baseline_name, valid_timestamp_ist, prediction
                FROM syn_preds
                WHERE station_id = 'site_A'
                  AND valid_timestamp_ist IN (TIMESTAMP '2024-01-01 08:00:00', TIMESTAMP '2024-01-01 09:00:00')
                ORDER BY baseline_name, valid_timestamp_ist
                """
            ).fetchall()
            lookup = {(r[0], str(r[1])): r[2] for r in rows}

            self.assertEqual(lookup[("origin_persistence", "2024-01-01 08:00:00")], 12.0)
            self.assertIsNone(lookup[("origin_persistence", "2024-01-01 09:00:00")])
            self.assertEqual(lookup[("rolling_mean_24h", "2024-01-01 08:00:00")], 14.0)
            self.assertEqual(lookup[("rolling_mean_24h", "2024-01-01 09:00:00")], 18.0)
            self.assertEqual(lookup[("rolling_mean_168h", "2024-01-01 08:00:00")], 11.0)
            self.assertIsNone(lookup[("rolling_mean_168h", "2024-01-01 09:00:00")])
            # Climatology uses eligible train only: (10+20)/2 = 15.0; unseen hour 9 stays NULL
            self.assertEqual(lookup[("seasonal_diurnal_climatology", "2024-01-01 08:00:00")], 15.0)
            self.assertIsNone(lookup[("seasonal_diurnal_climatology", "2024-01-01 09:00:00")])

            # 2. Mutating eval targets does NOT alter climatology
            con.execute("UPDATE syn_eval SET aq_value = 777.0 WHERE station_id = 'site_A'")
            fit_climatology(con, "syn_train", table_name="clim_tbl2", source_is_parquet=False)
            clim_val = con.execute(
                "SELECT climatology_pred FROM clim_tbl2 WHERE station_id = 'site_A' AND hour_ist = 8"
            ).fetchone()[0]
            self.assertEqual(clim_val, 15.0)

            # Restore and verify hand-calculated metrics + QA exclusion + safe R2
            con.execute("DROP TABLE syn_preds; DROP TABLE syn_eval; DROP TABLE syn_train;")
            self._create_synthetic_tables(con)
            fit_climatology(con, "syn_train", table_name="clim_tbl", source_is_parquet=False)
            con.execute(
                f"CREATE TEMP TABLE syn_preds AS {build_predictions_sql('syn_eval', 'era5_historical', 'val', 'clim_tbl', False)}"
            )
            metrics = compute_metrics(con, "syn_preds", source_is_parquet=False)
            m_map = {(m["station_id"], m["baseline_name"]): m for m in metrics}

            # site_A has 2 eligible rows (row 3 ineligible is excluded), rolling_mean_24h has both non-null:
            # y = [10, 20], yhat = [14, 18] -> errors = [4, 2] -> MAE = 3.0, RMSE = sqrt((16+4)/2) = sqrt(10)
            # y_mean = 15 -> ss_tot = 25 + 25 = 50, ss_res = 20 -> R2 = 1 - 20/50 = 0.6
            r24 = m_map[("site_A", "rolling_mean_24h")]
            self.assertEqual(r24["total_eligible_targets"], 2)
            self.assertEqual(r24["non_null_predictions"], 2)
            self.assertEqual(r24["coverage_pct"], 100.0)
            self.assertAlmostEqual(r24["mae"], 3.0, places=6)
            self.assertAlmostEqual(r24["rmse"], math.sqrt(10.0), places=6)
            self.assertAlmostEqual(r24["r2"], 0.6, places=6)

            # site_A origin_persistence: 1 of 2 eligible non-null -> coverage=50%, n=1 -> R2=None
            pers = m_map[("site_A", "origin_persistence")]
            self.assertEqual(pers["total_eligible_targets"], 2)
            self.assertEqual(pers["non_null_predictions"], 1)
            self.assertEqual(pers["coverage_pct"], 50.0)
            self.assertAlmostEqual(pers["mae"], 2.0, places=6)
            self.assertIsNone(pers["r2"])

            # site_B (n=1) and site_C (constant target 30.0) must have R2=None
            self.assertIsNone(m_map[("site_B", "rolling_mean_24h")]["r2"])
            self.assertIsNone(m_map[("site_C", "rolling_mean_24h")]["r2"])
            self.assertAlmostEqual(m_map[("site_C", "origin_persistence")]["mae"], 2.0, places=6)
        finally:
            con.close()


class TestBaselineOutputs(unittest.TestCase):
    def test_manifest_files_uniqueness_and_isolation(self) -> None:
        manifest_path = BASELINE_RESULTS_DIR / "baseline_manifest.json"
        self.assertTrue(manifest_path.exists(), f"Missing {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(tuple(manifest["baselines"]), BASELINE_NAMES)
        self.assertEqual(len(manifest["prediction_files"]), 12)

        con = duckdb.connect()
        try:
            for item in manifest["prediction_files"]:
                pq = Path(item["output_path"])
                self.assertTrue(pq.exists(), f"Missing {pq}")
                self.assertEqual(_sha256(pq), item["sha256"])

                # No duplicate prediction keys
                dups = con.execute(
                    f"""
                    SELECT COUNT(*) - COUNT(DISTINCT (baseline_name, station_id, parameter_name, valid_timestamp_ist))
                    FROM read_parquet('{pq.as_posix()}')
                    """
                ).fetchone()[0]
                self.assertEqual(dups, 0, f"Duplicate prediction keys in {pq}")

                # Protocol & horizon isolation
                distinct_meta = con.execute(
                    f"SELECT DISTINCT protocol, weather_model, lead_hours_nominal, split FROM read_parquet('{pq.as_posix()}')"
                ).fetchall()
                self.assertEqual(len(distinct_meta), 1)
                self.assertEqual(distinct_meta[0][0], item["protocol"])
                self.assertEqual(distinct_meta[0][2], item["lead_hours_nominal"])
                self.assertEqual(distinct_meta[0][3], item["split"])
        finally:
            con.close()

        csv_path = Path(manifest["metrics_csv_path"])
        self.assertTrue(csv_path.exists())
        # Verify both protocols and all 3 horizons exist in baseline_metrics.csv
        con = duckdb.connect()
        try:
            combos = con.execute(
                f"SELECT DISTINCT protocol, lead_hours_nominal, split FROM read_csv_auto('{csv_path.as_posix()}')"
            ).fetchall()
            self.assertEqual(len(combos), 12)
        finally:
            con.close()
