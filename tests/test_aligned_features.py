import json
import sys
import tempfile
import unittest
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "features"))
import build_aligned_dataset as bad  # noqa: E402


class TestAlignedFeatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.con = duckdb.connect()
        cls.era5_out = bad.OUTPUT_BASE_DIR / "era5_historical" / "aligned_era5_2019_2026.parquet"
        cls.icon_outs = {
            h: bad.OUTPUT_BASE_DIR / "icon_global_backtest" / f"aligned_icon_lead_{h}h.parquet"
            for h in bad.LEAD_HOURS_LIST
        }
        cls.manifest_path = bad.OUTPUT_BASE_DIR / "alignment_manifest.json"
        if not cls.manifest_path.exists():
            bad.run_alignment()
        cls.manifest = json.loads(cls.manifest_path.read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.con.close()

    def test_source_vs_output_row_counts_and_no_duplicates(self) -> None:
        src_total = self.con.execute(
            f"""
            SELECT COUNT(*) FROM read_parquet('{bad.AQ_PARQUET_PATH.as_posix()}')
            WHERE collected_at <= TIMESTAMP '{bad.AQ_EXPORT_CUTOFF_IST}'
            """
        ).fetchone()[0]
        era5_cnt, era5_uniq = self.con.execute(
            f"""
            SELECT COUNT(*), COUNT(DISTINCT (station_id, parameter_name, valid_timestamp_ist))
            FROM read_parquet('{self.era5_out.as_posix()}')
            """
        ).fetchone()
        self.assertEqual(era5_cnt, src_total)
        self.assertEqual(era5_uniq, era5_cnt)

        src_2024 = self.con.execute(
            f"""
            SELECT COUNT(*) FROM read_parquet('{bad.AQ_PARQUET_PATH.as_posix()}')
            WHERE collected_at >= TIMESTAMP '{bad.ICON_START_IST}'
              AND collected_at <= TIMESTAMP '{bad.AQ_EXPORT_CUTOFF_IST}'
            """
        ).fetchone()[0]
        for h, path in self.icon_outs.items():
            cnt, uniq = self.con.execute(
                f"""
                SELECT COUNT(*), COUNT(DISTINCT (station_id, parameter_name, valid_timestamp_ist))
                FROM read_parquet('{path.as_posix()}')
                """
            ).fetchone()
            self.assertEqual(cnt, src_2024, f"Lead {h}h row count mismatch (no 3x multiplication allowed)")
            self.assertEqual(uniq, cnt)

    def test_model_isolation_and_lead_isolation(self) -> None:
        era5_models = self.con.execute(
            f"SELECT LIST(DISTINCT weather_model) FROM read_parquet('{self.era5_out.as_posix()}') WHERE weather_model IS NOT NULL"
        ).fetchone()[0]
        self.assertEqual(era5_models, ["era5"])

        for h, path in self.icon_outs.items():
            models, leads = self.con.execute(
                f"""
                SELECT
                    LIST(DISTINCT weather_model) FILTER (WHERE weather_model IS NOT NULL),
                    LIST(DISTINCT lead_hours_nominal)
                FROM read_parquet('{path.as_posix()}')
                """
            ).fetchone()
            self.assertEqual(models, ["icon_global"])
            self.assertEqual(leads, [h])

    def test_qa_masking_and_raw_preservation(self) -> None:
        # 183h flatline at site_5106 PM2.5 == 81.0 must be strongly_suspicious and masked, raw value preserved
        rows = self.con.execute(
            f"""
            SELECT COUNT(*), MIN(aq_value), MAX(aq_value),
                   BOOL_OR(is_training_target_valid), BOOL_OR(is_primary_training_eligible)
            FROM read_parquet('{self.era5_out.as_posix()}')
            WHERE station_id = 'site_5106' AND parameter_name = 'PM2.5'
              AND valid_timestamp_ist BETWEEN TIMESTAMP '2023-02-03 14:00:00' AND TIMESTAMP '2023-02-11 04:00:00'
              AND qa_category = 'strongly_suspicious'
            """
        ).fetchone()
        self.assertEqual(rows[0], 183)
        self.assertEqual(rows[1], 81.0)
        self.assertEqual(rows[2], 81.0)
        self.assertFalse(rows[3])
        self.assertFalse(rows[4])

        # Exact 0.0 at site_5399 PM2.5 -> requires_further_investigation (excluded from primary training, raw preserved)
        zeros = self.con.execute(
            f"""
            SELECT COUNT(*), BOOL_OR(is_primary_training_eligible)
            FROM read_parquet('{self.era5_out.as_posix()}')
            WHERE station_id = 'site_5399' AND parameter_name = 'PM2.5' AND aq_value = 0.0
              AND qa_category = 'requires_further_investigation'
            """
        ).fetchone()
        self.assertEqual(zeros[0], 3)
        self.assertFalse(zeros[1])

    def test_null_weather_and_icon_gaps_preserved(self) -> None:
        # Jan 2024 pre-onset (Jan 1-18) must have NULL temperature_2m in ICON 24h while weather_matched = True
        jan_nulls = self.con.execute(
            f"""
            SELECT COUNT(*) FILTER (WHERE weather_matched AND temperature_2m IS NULL),
                   COUNT(*) FILTER (WHERE temperature_2m = 0.0)
            FROM read_parquet('{self.icon_outs[24].as_posix()}')
            WHERE valid_timestamp_ist >= TIMESTAMP '2024-01-01 00:00:00'
              AND valid_timestamp_ist < TIMESTAMP '2024-01-19 00:00:00'
            """
        ).fetchone()
        self.assertGreater(jan_nulls[0], 0)
        self.assertEqual(jan_nulls[1], 0)

        # April 2026 partial gap in ICON 24h must preserve NULL temperature_2m
        apr_nulls = self.con.execute(
            f"""
            SELECT COUNT(*) FILTER (WHERE weather_matched AND temperature_2m IS NULL)
            FROM read_parquet('{self.icon_outs[24].as_posix()}')
            WHERE valid_timestamp_ist >= TIMESTAMP '2026-04-01 00:00:00'
              AND valid_timestamp_ist < TIMESTAMP '2026-05-01 00:00:00'
            """
        ).fetchone()[0]
        self.assertGreater(apr_nulls, 0)

    def test_export_cutoff_respected(self) -> None:
        max_ts = self.con.execute(
            f"SELECT MAX(valid_timestamp_ist) FROM read_parquet('{self.era5_out.as_posix()}')"
        ).fetchone()[0]
        self.assertLessEqual(max_ts.strftime("%Y-%m-%d %H:%M:%S"), bad.AQ_EXPORT_CUTOFF_IST)

    def test_synthetic_confirmed_invalid_qa(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            aq_pq = root / "aq.parquet"
            flat_csv = root / "flat.csv"
            flags_csv = root / "flags.csv"
            sum_csv = root / "sum.csv"

            mem = duckdb.connect()
            mem.execute(
                f"""
                COPY (
                    SELECT 'site_5106' AS station_id, 'PM2.5' AS parameter_name,
                           TIMESTAMP '2024-01-01 00:00:00' AS collected_at, CAST(-5.0 AS DOUBLE) AS value
                    UNION ALL
                    SELECT 'site_5106', 'PM2.5', TIMESTAMP '2024-01-01 01:00:00', CAST(NULL AS DOUBLE)
                    UNION ALL
                    SELECT 'site_5106', 'PM2.5', TIMESTAMP '2024-01-01 02:00:00', CAST(12.5 AS DOUBLE)
                ) TO '{aq_pq.as_posix()}' (FORMAT PARQUET);
                """
            )
            flat_csv.write_text(
                "station_id,station_name,pollutant,repeated_value,run_length,duration_hours,start_timestamp,end_timestamp,category\n"
                "site_5106,Vile Parle West,PM2.5,99.0,6,6,2020-01-01 00:00,2020-01-01 05:00,long_flatline_ge4h\n",
                encoding="utf-8",
            )
            flags_csv.write_text(
                "station_id,station_name,pollutant,timestamp,value,prev_value,delta_1h,flag_type,robust_z\n"
                "site_5106,Vile Parle West,PM2.5,2020-01-02 00:00,99.0,,,top_extreme_high,4.0\n",
                encoding="utf-8",
            )
            sum_csv.write_text(
                "station_id,pollutant,iqr_3_0_upper_fence\nsite_5106,PM2.5,200.0\n",
                encoding="utf-8",
            )

            bad.create_qa_enriched_aq_view(mem, aq_pq, flat_csv, flags_csv, sum_csv)
            rows = mem.execute(
                "SELECT valid_timestamp_ist, aq_value, qa_category, is_training_target_valid, is_primary_training_eligible "
                "FROM aq_with_qa ORDER BY valid_timestamp_ist"
            ).fetchall()
            mem.close()

            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0][1], -5.0)
            self.assertEqual(rows[0][2], "confirmed_invalid")
            self.assertFalse(rows[0][3])
            self.assertFalse(rows[0][4])

            self.assertIsNone(rows[1][1])
            self.assertEqual(rows[1][2], "confirmed_invalid")
            self.assertFalse(rows[1][3])
            self.assertFalse(rows[1][4])

            self.assertEqual(rows[2][1], 12.5)
            self.assertEqual(rows[2][2], "plausible_environmental_event")
            self.assertTrue(rows[2][3])
            self.assertTrue(rows[2][4])

    def test_nominal_origin_aq_alignment(self) -> None:
        for h, path in self.icon_outs.items():
            bad_origin = self.con.execute(
                f"""
                SELECT COUNT(*) FROM read_parquet('{path.as_posix()}')
                WHERE origin_timestamp_nominal_ist != valid_timestamp_ist - INTERVAL '{h} hours'
                   OR origin_timestamp_nominal_ist >= valid_timestamp_ist
                """
            ).fetchone()[0]
            self.assertEqual(bad_origin, 0)

            mismatches = self.con.execute(
                f"""
                SELECT COUNT(*)
                FROM read_parquet('{path.as_posix()}') a
                JOIN read_parquet('{bad.AQ_PARQUET_PATH.as_posix()}') src
                  ON a.station_id = src.station_id
                 AND a.parameter_name = src.parameter_name
                 AND a.origin_timestamp_nominal_ist = src.collected_at
                WHERE a.origin_aq_value IS DISTINCT FROM src.value
                """
            ).fetchone()[0]
            self.assertEqual(mismatches, 0)

    def test_all_variable_null_preservation_april_2026(self) -> None:
        # 24h: temperature_2m, precipitation, surface_pressure, cloud_cover have April 2026 nulls
        r24 = self.con.execute(
            f"""
            SELECT
                COUNT(*) FILTER (WHERE temperature_2m IS NULL),
                COUNT(*) FILTER (WHERE precipitation IS NULL),
                COUNT(*) FILTER (WHERE surface_pressure IS NULL),
                COUNT(*) FILTER (WHERE cloud_cover IS NULL),
                COUNT(*) FILTER (WHERE relative_humidity_2m IS NULL)
            FROM read_parquet('{self.icon_outs[24].as_posix()}')
            WHERE valid_timestamp_ist >= TIMESTAMP '2026-04-01 00:00:00'
              AND valid_timestamp_ist < TIMESTAMP '2026-05-01 00:00:00'
            """
        ).fetchone()
        self.assertTrue(all(x > 0 for x in r24[:4]))
        self.assertEqual(r24[4], 0)

        # 48h: relative_humidity_2m, precipitation, cloud_cover have April 2026 nulls
        r48 = self.con.execute(
            f"""
            SELECT
                COUNT(*) FILTER (WHERE relative_humidity_2m IS NULL),
                COUNT(*) FILTER (WHERE precipitation IS NULL),
                COUNT(*) FILTER (WHERE cloud_cover IS NULL)
            FROM read_parquet('{self.icon_outs[48].as_posix()}')
            WHERE valid_timestamp_ist >= TIMESTAMP '2026-04-01 00:00:00'
              AND valid_timestamp_ist < TIMESTAMP '2026-05-01 00:00:00'
            """
        ).fetchone()
        self.assertTrue(all(x > 0 for x in r48))

        # 72h: temperature_2m, surface_pressure have April 2026 nulls
        r72 = self.con.execute(
            f"""
            SELECT
                COUNT(*) FILTER (WHERE temperature_2m IS NULL),
                COUNT(*) FILTER (WHERE surface_pressure IS NULL)
            FROM read_parquet('{self.icon_outs[72].as_posix()}')
            WHERE valid_timestamp_ist >= TIMESTAMP '2026-04-01 00:00:00'
              AND valid_timestamp_ist < TIMESTAMP '2026-05-01 00:00:00'
            """
        ).fetchone()
        self.assertTrue(all(x > 0 for x in r72))

    def test_station_grid_mapping_uniqueness_and_shared_cells(self) -> None:
        for map_path in (bad.ERA5_MAP_CSV, bad.ICON_MAP_CSV):
            rows = self.con.execute(
                f"SELECT station_id, grid_id FROM read_csv_auto('{map_path.as_posix()}')"
            ).fetchall()
            self.assertEqual(len(rows), 3)
            mapping = dict(rows)
            self.assertEqual(len(mapping), 3)
            self.assertEqual(mapping["site_5106"], mapping["site_5399"])
            self.assertNotEqual(mapping["site_5102"], mapping["site_5106"])

    def test_manifest_sha256_checksums(self) -> None:
        era5_entry = self.manifest["era5_historical"]
        self.assertEqual(bad.compute_sha256(Path(era5_entry["output_path"])), era5_entry["sha256"])
        for entry in self.manifest["icon_global_backtest"]:
            self.assertEqual(bad.compute_sha256(Path(entry["output_path"])), entry["sha256"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
