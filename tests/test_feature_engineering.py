import json
import math
import sys
import unittest
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "features"))
import air_quality as aq_mod  # noqa: E402
import build_aligned_dataset as bad  # noqa: E402
import build_features as bf  # noqa: E402
import temporal as temp_mod  # noqa: E402
import weather as w_mod  # noqa: E402


class TestFeatureEngineeringUnit(unittest.TestCase):
    def setUp(self) -> None:
        self.con = duckdb.connect()

    def tearDown(self) -> None:
        self.con.close()

    def test_1_temporal_cyclical_and_seasons(self) -> None:
        sql = f"""
        WITH pts AS (
            SELECT TIMESTAMP '2024-01-15 00:00:00' AS valid_timestamp_ist UNION ALL
            SELECT TIMESTAMP '2024-04-15 06:00:00' UNION ALL
            SELECT TIMESTAMP '2024-08-15 12:00:00' UNION ALL
            SELECT TIMESTAMP '2024-11-16 18:00:00'
        )
        SELECT {temp_mod.temporal_select_sql('valid_timestamp_ist')} FROM pts
        """
        rows = self.con.execute(sql).fetchall()
        # Season codes: Jan=0, Apr=1, Aug=2, Nov=3
        self.assertEqual([r[4] for r in rows], [0, 1, 2, 3])
        # Weekend check: 2024-11-16 is Saturday (day_of_week=5 -> is_weekend=True)
        self.assertEqual(rows[3][1], 5)
        self.assertTrue(rows[3][2])
        for r in rows:
            self.assertAlmostEqual(r[5] ** 2 + r[6] ** 2, 1.0, places=6)  # hour_sin^2 + hour_cos^2
            self.assertAlmostEqual(r[7] ** 2 + r[8] ** 2, 1.0, places=6)  # dow
            self.assertAlmostEqual(r[9] ** 2 + r[10] ** 2, 1.0, places=6)  # month

    def test_2_wind_direction_signs(self) -> None:
        self.con.execute(
            """
            CREATE TEMP TABLE w_dir AS
            SELECT 'g1' AS grid_id, TIMESTAMP '2024-01-01 00:00:00' AS timestamp_ist,
                   19.0 AS grid_lat, 73.0 AS grid_lon, 'era5' AS model, 'open-meteo' AS source,
                   25.0 AS temperature_2m, 60.0 AS relative_humidity_2m, 10.0 AS wind_speed_10m,
                   0.0 AS wind_direction_10m, 0.0 AS precipitation, 1010.0 AS surface_pressure, 10.0 AS cloud_cover
            UNION ALL SELECT 'g1', TIMESTAMP '2024-01-01 01:00:00', 19.0, 73.0, 'era5', 'open-meteo', 25.0, 60.0, 10.0, 90.0, 0.0, 1010.0, 10.0
            UNION ALL SELECT 'g1', TIMESTAMP '2024-01-01 02:00:00', 19.0, 73.0, 'era5', 'open-meteo', 25.0, 60.0, 10.0, 180.0, 0.0, 1010.0, 10.0
            UNION ALL SELECT 'g1', TIMESTAMP '2024-01-01 03:00:00', 19.0, 73.0, 'era5', 'open-meteo', 25.0, 60.0, 10.0, 270.0, 0.0, 1010.0, 10.0
            """
        )
        cte = w_mod.build_weather_features_cte("w_dir", ts_col="timestamp_ist", include_lead=False)
        rows = self.con.execute(
            f"WITH {cte} SELECT wind_direction_10m, wind_u, wind_v FROM weather_with_dynamics ORDER BY weather_ts_ist"
        ).fetchall()
        # 0° -> u=0, v=-10; 90° -> u=-10, v=0; 180° -> u=0, v=+10; 270° -> u=+10, v=0
        self.assertAlmostEqual(rows[0][1], 0.0, places=5)
        self.assertAlmostEqual(rows[0][2], -10.0, places=5)
        self.assertAlmostEqual(rows[1][1], -10.0, places=5)
        self.assertAlmostEqual(rows[1][2], 0.0, places=5)
        self.assertAlmostEqual(rows[2][1], 0.0, places=5)
        self.assertAlmostEqual(rows[2][2], 10.0, places=5)
        self.assertAlmostEqual(rows[3][1], 10.0, places=5)
        self.assertAlmostEqual(rows[3][2], 0.0, places=5)

    def test_3_magnus_dew_point_and_vpd(self) -> None:
        self.con.execute(
            """
            CREATE TEMP TABLE w_thermo AS
            SELECT 'g1' AS grid_id, TIMESTAMP '2024-01-01 00:00:00' AS timestamp_ist,
                   19.0 AS grid_lat, 73.0 AS grid_lon, 'era5' AS model, 'open-meteo' AS source,
                   30.0 AS temperature_2m, 50.0 AS relative_humidity_2m, 5.0 AS wind_speed_10m,
                   90.0 AS wind_direction_10m, 0.0 AS precipitation, 1010.0 AS surface_pressure, 10.0 AS cloud_cover
            UNION ALL
            SELECT 'g1', TIMESTAMP '2024-01-01 01:00:00', 19.0, 73.0, 'era5', 'open-meteo',
                   25.0, 100.0, 5.0, 90.0, 0.0, 1010.0, 10.0
            """
        )
        cte = w_mod.build_weather_features_cte("w_thermo", ts_col="timestamp_ist", include_lead=False)
        rows = self.con.execute(
            f"WITH {cte} SELECT dew_point_approx_c, vpd_hpa FROM weather_with_dynamics ORDER BY weather_ts_ist"
        ).fetchall()
        # At T=30C, RH=50%: dew point ~ 18.4C, VPD > 0
        self.assertTrue(18.0 < rows[0][0] < 19.0)
        self.assertGreater(rows[0][1], 20.0)
        # At RH=100%, dew point == T and VPD == 0
        self.assertAlmostEqual(rows[1][0], 25.0, places=4)
        self.assertAlmostEqual(rows[1][1], 0.0, places=4)

    def test_4_5_6_aq_gaps_boundaries_and_ineligible_exclusion(self) -> None:
        # Synthetic series:
        # - site_5106 PM2.5 at 00:00=10, 01:00=999 (ineligible!), 02:00=20, 03:00..11:00 missing, 12:00=30, target at 12:00 + 24h
        # - site_5106 PM10 at 00:00=500 (must NOT bleed into PM2.5)
        # - site_5399 PM2.5 at 00:00=800 (must NOT bleed into site_5106)
        self.con.execute(
            """
            CREATE TEMP TABLE syn_aq AS
            SELECT 'site_5106' AS station_id, 'PM2.5' AS parameter_name, TIMESTAMP '2024-01-01 00:00:00' AS valid_timestamp_ist, 10.0 AS aq_value, 'plausible_environmental_event' AS qa_category, 'ok' AS qa_reason, TRUE AS is_training_target_valid, TRUE AS is_primary_training_eligible
            UNION ALL SELECT 'site_5106', 'PM2.5', TIMESTAMP '2024-01-01 01:00:00', 999.0, 'strongly_suspicious', 'flatline', FALSE, FALSE
            UNION ALL SELECT 'site_5106', 'PM2.5', TIMESTAMP '2024-01-01 02:00:00', 20.0, 'plausible_environmental_event', 'ok', TRUE, TRUE
            UNION ALL SELECT 'site_5106', 'PM2.5', TIMESTAMP '2024-01-01 12:00:00', 30.0, 'plausible_environmental_event', 'ok', TRUE, TRUE
            UNION ALL SELECT 'site_5106', 'PM2.5', TIMESTAMP '2024-01-02 12:00:00', 40.0, 'plausible_environmental_event', 'ok', TRUE, TRUE
            UNION ALL SELECT 'site_5106', 'PM10', TIMESTAMP '2024-01-01 12:00:00', 500.0, 'plausible_environmental_event', 'ok', TRUE, TRUE
            UNION ALL SELECT 'site_5399', 'PM2.5', TIMESTAMP '2024-01-01 12:00:00', 800.0, 'plausible_environmental_event', 'ok', TRUE, TRUE
            """
        )
        cte = aq_mod.build_aq_origin_features_cte("syn_aq", lead_hours=24)
        row = self.con.execute(
            f"""
            WITH {cte}
            SELECT aq_origin_lag_0h, aq_origin_lag_1h, aq_roll_mean_24h, aq_roll_count_24h
            FROM aq_with_origin_features
            WHERE station_id = 'site_5106' AND parameter_name = 'PM2.5'
              AND valid_timestamp_ist = TIMESTAMP '2024-01-02 12:00:00'
            """
        ).fetchone()
        # Origin is 2024-01-01 12:00 -> lag_0h=30.0, lag_1h (11:00) is NULL across gap,
        # rolling 24h mean excludes 999.0 and other stations/params -> mean(10, 20, 30) = 20.0, count = 3
        self.assertEqual(row[0], 30.0)
        self.assertIsNone(row[1])
        self.assertAlmostEqual(row[2], 20.0, places=5)
        self.assertEqual(row[3], 3)

    def test_9_precipitation_null_handling(self) -> None:
        # 6 hours where 1 hour is NULL -> precip_roll_sum_6h must be NULL (not partial sum or 0)
        self.con.execute(
            """
            CREATE TEMP TABLE w_prec AS
            SELECT 'g1' AS grid_id, TIMESTAMP '2024-08-01 00:00:00' AS timestamp_ist, 19.0 AS grid_lat, 73.0 AS grid_lon, 'era5' AS model, 'open-meteo' AS source, 25.0 AS temperature_2m, 80.0 AS relative_humidity_2m, 5.0 AS wind_speed_10m, 180.0 AS wind_direction_10m, 1.0 AS precipitation, 1008.0 AS surface_pressure, 90.0 AS cloud_cover
            UNION ALL SELECT 'g1', TIMESTAMP '2024-08-01 01:00:00', 19.0, 73.0, 'era5', 'open-meteo', 25.0, 80.0, 5.0, 180.0, 2.0, 1008.0, 90.0
            UNION ALL SELECT 'g1', TIMESTAMP '2024-08-01 02:00:00', 19.0, 73.0, 'era5', 'open-meteo', 25.0, 80.0, 5.0, 180.0, NULL, 1008.0, 90.0
            UNION ALL SELECT 'g1', TIMESTAMP '2024-08-01 03:00:00', 19.0, 73.0, 'era5', 'open-meteo', 25.0, 80.0, 5.0, 180.0, 3.0, 1008.0, 90.0
            UNION ALL SELECT 'g1', TIMESTAMP '2024-08-01 04:00:00', 19.0, 73.0, 'era5', 'open-meteo', 25.0, 80.0, 5.0, 180.0, 4.0, 1008.0, 90.0
            UNION ALL SELECT 'g1', TIMESTAMP '2024-08-01 05:00:00', 19.0, 73.0, 'era5', 'open-meteo', 25.0, 80.0, 5.0, 180.0, 5.0, 1008.0, 90.0
            """
        )
        cte = w_mod.build_weather_features_cte("w_prec", ts_col="timestamp_ist", include_lead=False)
        val = self.con.execute(
            f"WITH {cte} SELECT precip_roll_sum_6h FROM weather_with_dynamics WHERE weather_ts_ist = TIMESTAMP '2024-08-01 05:00:00'"
        ).fetchone()[0]
        self.assertIsNone(val)


class TestFeatureEngineeringOutputs(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.con = duckdb.connect()
        cls.manifest_path = bf.OUTPUT_BASE_DIR / "feature_manifest.json"
        if not cls.manifest_path.exists():
            bf.run_feature_pipeline()
        cls.manifest = json.loads(cls.manifest_path.read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.con.close()

    def test_7_no_future_weather_in_era5(self) -> None:
        # Compare ERA5 feature temperature_2m at valid_timestamp_ist against raw ERA5 at origin_timestamp_nominal_ist
        p24 = Path(self.manifest["era5_historical"][0]["output_path"])
        mismatches = self.con.execute(
            f"""
            SELECT COUNT(*)
            FROM read_parquet('{p24.as_posix()}') f
            JOIN read_parquet('{bf.ERA5_PARQUET_GLOB.as_posix()}') raw_w
              ON f.grid_id = raw_w.grid_id
             AND f.origin_timestamp_nominal_ist = raw_w.timestamp_ist
            WHERE f.temperature_2m IS DISTINCT FROM raw_w.temperature_2m
            """
        ).fetchone()[0]
        self.assertEqual(mismatches, 0)

    def test_8_correct_icon_lead_isolation(self) -> None:
        for entry in self.manifest["icon_global_backtest"]:
            h = entry["lead_hours_nominal"]
            p = Path(entry["output_path"])
            models, leads = self.con.execute(
                f"""
                SELECT LIST(DISTINCT weather_model) FILTER (WHERE weather_model IS NOT NULL),
                       LIST(DISTINCT lead_hours_nominal)
                FROM read_parquet('{p.as_posix()}')
                """
            ).fetchone()
            self.assertEqual(models, ["icon_global"])
            self.assertEqual(leads, [h])

    def test_10_schema_separation(self) -> None:
        roles = self.manifest["column_roles"]
        fset = set(roles["feature_cols"])
        self.assertEqual(fset & set(roles["target_cols"]), set())
        self.assertEqual(fset & set(roles["qa_cols"]), set())
        self.assertEqual(fset & set(roles["metadata_cols"]), set())

    def test_11_output_row_counts_and_key_uniqueness(self) -> None:
        src_era5_cnt = self.con.execute(
            f"SELECT COUNT(*) FROM read_parquet('{bf.ALIGNED_ERA5_PATH.as_posix()}')"
        ).fetchone()[0]
        for entry in self.manifest["era5_historical"]:
            self.assertEqual(entry["rows"], src_era5_cnt)
            self.assertEqual(entry["unique_keys"], entry["rows"])

        for entry in self.manifest["icon_global_backtest"]:
            h = entry["lead_hours_nominal"]
            src_icon_cnt = self.con.execute(
                f"SELECT COUNT(*) FROM read_parquet('{(bf.ALIGNED_ICON_DIR / f'aligned_icon_lead_{h}h.parquet').as_posix()}')"
            ).fetchone()[0]
            self.assertEqual(entry["rows"], src_icon_cnt)
            self.assertEqual(entry["unique_keys"], entry["rows"])

    def test_12_manifest_checksums(self) -> None:
        for entry in self.manifest["era5_historical"] + self.manifest["icon_global_backtest"]:
            self.assertEqual(bad.compute_sha256(Path(entry["output_path"])), entry["sha256"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
