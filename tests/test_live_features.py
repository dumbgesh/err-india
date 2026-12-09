import json
import math
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import duckdb

from src.config import load_app_config
from src.contracts import IST, format_ist_timestamp
from src.features.live_features import (
    LiveFeatureGenerationError,
    generate_live_features,
)
from src.ingestion.live_aq_ingest import build_observation_key, init_live_aq_db
from src.ingestion.live_weather_ingest import init_live_weather_db
from src.models.model_utils import load_declared_feature_cols


class LiveFeaturesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = Path(tempfile.mkdtemp(prefix="err_live_feat_test_"))
        self._config_dir = self._tmpdir / "config"
        shutil.copytree(Path("config"), self._config_dir)

        settings_path = self._config_dir / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["storage"]["live_aq_db"] = str(self._tmpdir / "live" / "aq.duckdb")
        settings["storage"]["live_weather_db"] = str(self._tmpdir / "live" / "wx.duckdb")
        settings["storage"]["live_features_db"] = str(self._tmpdir / "live" / "feat.duckdb")
        settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

        self.cfg = load_app_config(
            config_dir=self._config_dir,
            env={"ERR_ENV": "development"},
            use_dotenv=False,
            require_secrets=False,
            require_openaq_secret=False,
        )
        self.origin_ist = datetime(2026, 12, 9, 13, 0, tzinfo=IST)
        self._seed_live_dbs()

    def tearDown(self) -> None:
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def _seed_live_dbs(self) -> None:
        aq_db = self.cfg.storage["live_aq_db"]
        wx_db = self.cfg.storage["live_weather_db"]
        aq_db.parent.mkdir(parents=True, exist_ok=True)

        aq_conn = duckdb.connect(str(aq_db))
        try:
            init_live_aq_db(aq_conn)
            obs_rows = []
            # Seed site_5102 PM2.5 for [origin - 168h .. origin] AND 1 future row (+1h) to test leakage guard
            for h_back in range(0, 169):
                ts = self.origin_ist - timedelta(hours=h_back)
                val = 100.0 + float(h_back)
                obs_rows.append(
                    (
                        build_observation_key("site_5102", "PM2.5", ts),
                        "site_5102",
                        "PM2.5",
                        format_ist_timestamp(ts),
                        val,
                        val,
                        "ug/m3",
                        "openaq_v3",
                        "unscreened",
                        False,
                        False,
                        None,
                        format_ist_timestamp(self.origin_ist),
                        format_ist_timestamp(self.origin_ist),
                        "seed_run",
                        "11611",
                        "12236426",
                        format_ist_timestamp(ts),
                        "IITM",
                        "CPCB",
                        "unresolved_null_in_api_metadata",
                    )
                )
            # Future observation (+1h) must NEVER leak into origin_ist features
            future_ts = self.origin_ist + timedelta(hours=1)
            obs_rows.append(
                (
                    build_observation_key("site_5102", "PM2.5", future_ts),
                    "site_5102",
                    "PM2.5",
                    format_ist_timestamp(future_ts),
                    9999.0,
                    9999.0,
                    "ug/m3",
                    "openaq_v3",
                    "unscreened",
                    False,
                    False,
                    None,
                    format_ist_timestamp(self.origin_ist),
                    format_ist_timestamp(self.origin_ist),
                    "seed_run",
                    "11611",
                    "12236426",
                    format_ist_timestamp(future_ts),
                    "IITM",
                    "CPCB",
                    "unresolved_null_in_api_metadata",
                )
            )
            # Stale site_5399 PM2.5 (10h old -> > 3h threshold)
            stale_ts = self.origin_ist - timedelta(hours=10)
            obs_rows.append(
                (
                    build_observation_key("site_5399", "PM2.5", stale_ts),
                    "site_5399",
                    "PM2.5",
                    format_ist_timestamp(stale_ts),
                    55.0,
                    55.0,
                    "ug/m3",
                    "openaq_v3",
                    "unscreened",
                    False,
                    False,
                    None,
                    format_ist_timestamp(self.origin_ist),
                    format_ist_timestamp(self.origin_ist),
                    "seed_run",
                    "12024",
                    "12442196",
                    format_ist_timestamp(stale_ts),
                    "IITM",
                    "CPCB",
                    "unresolved_null_in_api_metadata",
                )
            )
            aq_conn.executemany(
                "INSERT INTO aq_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                obs_rows,
            )
            aq_conn.executemany(
                "INSERT INTO aq_sensor_freshness VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                [
                    ("openaq_v3|site_5102|PM2.5", "site_5102", "PM2.5", "openaq_v3", "11611", "12236426", True, "fresh", format_ist_timestamp(self.origin_ist), 0.0, format_ist_timestamp(self.origin_ist), "seed_run", None),
                    ("openaq_v3|site_5102|PM10", "site_5102", "PM10", "openaq_v3", "11611", "12236425", True, "offline", None, None, format_ist_timestamp(self.origin_ist), "seed_run", None),
                    ("openaq_v3|site_5106|PM2.5", "site_5106", "PM2.5", "openaq_v3", "6987", "12235851", False, "disabled", None, None, format_ist_timestamp(self.origin_ist), "seed_run", "discontinued"),
                    ("openaq_v3|site_5106|PM10", "site_5106", "PM10", "openaq_v3", "6987", "12235850", False, "disabled", None, None, format_ist_timestamp(self.origin_ist), "seed_run", "discontinued"),
                    ("openaq_v3|site_5399|PM2.5", "site_5399", "PM2.5", "openaq_v3", "12024", "12442196", True, "stale", format_ist_timestamp(stale_ts), 10.0, format_ist_timestamp(self.origin_ist), "seed_run", None),
                ],
            )
        finally:
            aq_conn.close()

        wx_conn = duckdb.connect(str(wx_db))
        try:
            init_live_weather_db(wx_conn)
            wx_rows = []
            fetched_ok = format_ist_timestamp(self.origin_ist - timedelta(minutes=10))
            fetched_future = format_ist_timestamp(self.origin_ist + timedelta(hours=2))

            # Seed run_ok (fetched <= origin) for both grids over [-6h .. +75h]
            for gid, lat, lon in [
                ("grid_19.25_72.875", 19.25, 72.875),
                ("grid_19.125_72.875", 19.125, 72.875),
            ]:
                for h in range(-6, 76):
                    vdt = self.origin_ist + timedelta(hours=h)
                    # Make precip None at +48h for grid_19.25_72.875 to test missing weather propagation
                    precip = None if (gid == "grid_19.25_72.875" and h == 48) else 1.0
                    wx_rows.append(
                        (
                            f"run_ok|{gid}|{format_ist_timestamp(vdt)}",
                            "run_ok",
                            gid,
                            lat,
                            lon,
                            lat,
                            lon,
                            format_ist_timestamp(vdt),
                            float(h),
                            "icon_global",
                            "open-meteo-forecast-live",
                            fetched_ok,
                            None,
                            30.0 + 0.1 * h,
                            60.0,
                            10.0,
                            90.0,  # East wind -> wind_u = -10.0, wind_v ~ 0.0
                            precip,
                            1010.0 + 0.1 * h,
                            20.0,
                            json.dumps(["precipitation"] if precip is None else []),
                            json.dumps([]),
                            "wx_seed_1",
                        )
                    )
                # Also seed run_future (fetched > origin) to verify leakage prevention
                vdt24 = self.origin_ist + timedelta(hours=24)
                wx_rows.append(
                    (
                        f"run_future|{gid}|{format_ist_timestamp(vdt24)}",
                        "run_future",
                        gid,
                        lat,
                        lon,
                        lat,
                        lon,
                        format_ist_timestamp(vdt24),
                        24.0,
                        "icon_global",
                        "open-meteo-forecast-live",
                        fetched_future,
                        None,
                        99.0,
                        99.0,
                        99.0,
                        99.0,
                        99.0,
                        999.0,
                        99.0,
                        json.dumps([]),
                        json.dumps([]),
                        "wx_seed_2",
                    )
                )
            wx_conn.executemany(
                "INSERT INTO icon_grid_forecasts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                wx_rows,
            )
            wx_conn.executemany(
                "INSERT INTO weather_ingestion_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                [
                    ("wx_seed_1", "run_ok", fetched_ok, fetched_ok, "{}", 200, "success", "[]", "[]", "[]", 96, 164, 0, 0, False, None),
                    ("wx_seed_2", "run_future", fetched_future, fetched_future, "{}", 200, "success", "[]", "[]", "[]", 96, 2, 0, 0, False, None),
                ],
            )
        finally:
            wx_conn.close()

    def test_schema_lags_weather_leakage_guards_and_idempotency(self) -> None:
        declared_cols = load_declared_feature_cols()
        self.assertEqual(len(declared_cols), 39)

        res1 = generate_live_features(
            self.cfg,
            forecast_origin_ist=self.origin_ist,
            now_ist=self.origin_ist,
        )
        # 3 stations x 2 parameters x 3 horizons = 18 rows
        self.assertEqual(res1.rows_generated, 18)
        self.assertEqual(res1.rows_inserted, 18)
        self.assertEqual(res1.rows_updated, 0)
        self.assertEqual(res1.forecast_run_id, "run_ok")

        # Idempotent re-run
        res2 = generate_live_features(
            self.cfg,
            forecast_origin_ist=self.origin_ist,
            forecast_run_id="run_ok",
            now_ist=self.origin_ist,
        )
        self.assertEqual(res2.rows_inserted, 0)
        self.assertEqual(res2.rows_updated, 18)

        conn = duckdb.connect(str(self.cfg.storage["live_features_db"]))
        try:
            cols = [r[0] for r in conn.execute("DESCRIBE live_model_features;").fetchall()]
            for c in declared_cols:
                self.assertIn(c, cols)
            self.assertNotIn("aq_value", cols)

            # Check site_5102 PM2.5 @ 24h: future 9999.0 did NOT leak, lags & derived weather exact
            row24 = conn.execute(
                """
                SELECT aq_freshness_status, aq_roll_mean_168h_available, aq_history_sufficient,
                       aq_origin_lag_0h, aq_origin_lag_1h, aq_origin_lag_24h, aq_origin_lag_48h, aq_origin_lag_168h,
                       aq_roll_count_24h, aq_roll_count_72h, aq_roll_count_168h, aq_origin_diff_24h,
                       wind_u, wind_v, temp_change_3h, pressure_tendency_3h, precip_roll_sum_6h
                FROM live_model_features
                WHERE station_id = 'site_5102' AND parameter_name = 'PM2.5' AND horizon_hours = 24;
                """
            ).fetchone()
            self.assertEqual(row24[0], "fresh")
            self.assertTrue(row24[1])
            self.assertTrue(row24[2])
            self.assertAlmostEqual(row24[3], 100.0)  # lag_0h
            self.assertAlmostEqual(row24[4], 101.0)  # lag_1h
            self.assertAlmostEqual(row24[5], 124.0)  # lag_24h
            self.assertAlmostEqual(row24[6], 148.0)  # lag_48h
            self.assertAlmostEqual(row24[7], 268.0)  # lag_168h
            self.assertEqual(row24[8], 24)
            self.assertEqual(row24[9], 72)
            self.assertEqual(row24[10], 168)
            self.assertAlmostEqual(row24[11], -24.0)  # diff_24h = 100 - 124
            self.assertAlmostEqual(row24[12], -10.0, places=5)  # wind_u at 90 deg
            self.assertAlmostEqual(row24[13], 0.0, places=5)    # wind_v at 90 deg
            self.assertAlmostEqual(row24[14], 0.3, places=5)    # temp_change_3h
            self.assertAlmostEqual(row24[15], 0.3, places=5)    # pressure_tendency_3h
            self.assertAlmostEqual(row24[16], 6.0, places=5)    # precip_roll_sum_6h

            # Check site_5102 PM2.5 @ 48h: missing precipitation propagates to precip_roll_sum_6h=NULL
            row48 = conn.execute(
                """
                SELECT precipitation, precip_roll_sum_6h, missing_features_json
                FROM live_model_features
                WHERE station_id = 'site_5102' AND parameter_name = 'PM2.5' AND horizon_hours = 48;
                """
            ).fetchone()
            self.assertIsNone(row48[0])
            self.assertIsNone(row48[1])
            self.assertIn("precipitation", json.loads(row48[2]))
            self.assertIn("precip_roll_sum_6h", json.loads(row48[2]))

            # Check disabled site_5106 and stale site_5399: missing_168h preserved as NULL/False
            for sid, exp_status in [("site_5106", "disabled"), ("site_5399", "stale")]:
                st_row = conn.execute(
                    """
                    SELECT aq_freshness_status, aq_roll_mean_168h_available, aq_roll_mean_168h, aq_origin_lag_0h
                    FROM live_model_features
                    WHERE station_id = ? AND parameter_name = 'PM2.5' AND horizon_hours = 24;
                    """,
                    [sid],
                ).fetchone()
                self.assertEqual(st_row[0], exp_status)
                self.assertFalse(st_row[1])
                self.assertIsNone(st_row[2])
                self.assertIsNone(st_row[3])
        finally:
            conn.close()

    def test_future_weather_run_rejected(self) -> None:
        with self.assertRaises(LiveFeatureGenerationError):
            generate_live_features(
                self.cfg,
                forecast_origin_ist=self.origin_ist,
                forecast_run_id="run_future",
                now_ist=self.origin_ist,
            )


if __name__ == "__main__":
    unittest.main()
