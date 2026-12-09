import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import duckdb

from src.aqi.cpcb_aqi import (
    AQICalculationError,
    SubIndexResult,
    compute_forecast_experimental_aqi,
    compute_observed_24h_aqi,
    compute_pollutant_subindex,
    evaluate_overall_cpcb_aqi,
    persist_aqi_results,
)
from src.config import load_app_config
from src.contracts import IST, format_ist_timestamp
from src.ingestion.live_aq_ingest import build_observation_key, init_live_aq_db
from src.models.live_inference import init_serving_db


class CPCBAQITests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = Path(tempfile.mkdtemp(prefix="err_cpcb_aqi_test_"))
        self._config_dir = self._tmpdir / "config"
        shutil.copytree(Path("config"), self._config_dir)

        settings_path = self._config_dir / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["storage"]["live_aq_db"] = str(self._tmpdir / "live" / "aq.duckdb")
        settings["storage"]["serving_db"] = str(self._tmpdir / "live" / "serving.duckdb")
        settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

        self.cfg = load_app_config(
            config_dir=self._config_dir,
            env={"ERR_ENV": "development"},
            use_dotenv=False,
            require_secrets=False,
            require_openaq_secret=False,
        )
        self.as_of = datetime(2026, 12, 9, 11, 0, tzinfo=IST)

    def tearDown(self) -> None:
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def test_pm25_and_pm10_exact_breakpoint_boundaries(self) -> None:
        pm25_cases = [
            (0.0, 0, "Good"),
            (30.0, 50, "Good"),
            (31.0, 51, "Satisfactory"),
            (60.0, 100, "Satisfactory"),
            (61.0, 101, "Moderate"),
            (90.0, 200, "Moderate"),
            (91.0, 201, "Poor"),
            (120.0, 300, "Poor"),
            (121.0, 301, "Very Poor"),
            (250.0, 400, "Very Poor"),
        ]
        for conc, exp_idx, exp_cat in pm25_cases:
            res = compute_pollutant_subindex("PM2.5", conc)
            self.assertEqual(res.sub_index, exp_idx, f"PM2.5={conc}")
            self.assertEqual(res.category, exp_cat, f"PM2.5={conc}")

        pm10_cases = [
            (0.0, 0, "Good"),
            (50.0, 50, "Good"),
            (51.0, 51, "Satisfactory"),
            (100.0, 100, "Satisfactory"),
            (101.0, 101, "Moderate"),
            (250.0, 200, "Moderate"),
            (251.0, 201, "Poor"),
            (350.0, 300, "Poor"),
            (351.0, 301, "Very Poor"),
            (430.0, 400, "Very Poor"),
        ]
        for conc, exp_idx, exp_cat in pm10_cases:
            res = compute_pollutant_subindex("PM10", conc)
            self.assertEqual(res.sub_index, exp_idx, f"PM10={conc}")
            self.assertEqual(res.category, exp_cat, f"PM10={conc}")

    def test_midpoint_interpolation_and_out_of_range_and_units(self) -> None:
        # PM2.5 = 45 -> ((100-51)/(60-31))*(45-31)+51 = 74.66 -> 75
        self.assertEqual(compute_pollutant_subindex("PM2.5", 45.0).sub_index, 75)
        # PM10 = 175 -> ((200-101)/(250-101))*(175-101)+101 = 150.17 -> 150
        self.assertEqual(compute_pollutant_subindex("PM10", 175.0).sub_index, 150)

        # Above defined upper breakpoint -> Severe, sub_index=None, flagged
        s25 = compute_pollutant_subindex("PM2.5", 300.0)
        self.assertIsNone(s25.sub_index)
        self.assertEqual(s25.category, "Severe")
        self.assertTrue(s25.exceeds_defined_upper_breakpoint)

        s10 = compute_pollutant_subindex("PM10", 450.0)
        self.assertIsNone(s10.sub_index)
        self.assertEqual(s10.category, "Severe")
        self.assertTrue(s10.exceeds_defined_upper_breakpoint)

        # Negative, NaN, unsupported pollutant, bad unit -> raise
        with self.assertRaises(AQICalculationError):
            compute_pollutant_subindex("PM2.5", -1.0)
        with self.assertRaises(AQICalculationError):
            compute_pollutant_subindex("PM2.5", float("nan"))
        with self.assertRaises(AQICalculationError):
            compute_pollutant_subindex("PM2.5", 20.0, unit="ppb")
        with self.assertRaises(AQICalculationError):
            compute_pollutant_subindex("CO2", 20.0)

    def test_overall_aqi_3_pollutant_and_mandatory_pm_rules(self) -> None:
        s_pm25 = compute_pollutant_subindex("PM2.5", 60.0)  # 100
        s_pm10 = compute_pollutant_subindex("PM10", 175.0)  # 150
        s_no2 = SubIndexResult("NO2", 40.0, 40, 50, "Good", False, "valid")
        s_so2 = SubIndexResult("SO2", 20.0, 20, 25, "Good", False, "valid")
        s_co = SubIndexResult("CO", 1.0, 1, 50, "Good", False, "valid")

        # 2 pollutants (PM2.5 + PM10 only) -> NOT eligible for official CPCB AQI
        res2 = evaluate_overall_cpcb_aqi({"PM2.5": s_pm25, "PM10": s_pm10})
        self.assertFalse(res2["official_eligible"])
        self.assertIsNone(res2["official_aqi"])
        self.assertEqual(res2["official_status"], "insufficient_pollutants_for_official_cpcb_aqi")
        self.assertEqual(res2["aqi_scope"], "particulate_2_pollutant_partial")
        self.assertEqual(res2["pm_partial_sub_index"], 150)
        self.assertEqual(res2["dominant_particulate_pollutant"], "PM10")

        # 3 pollutants with PM10 -> official CPCB AQI eligible
        res3 = evaluate_overall_cpcb_aqi({"PM2.5": s_pm25, "PM10": s_pm10, "NO2": s_no2})
        self.assertTrue(res3["official_eligible"])
        self.assertEqual(res3["official_aqi"], 150)
        self.assertEqual(res3["official_category"], "Moderate")
        self.assertEqual(res3["dominant_official_pollutant"], "PM10")

        # 3 gaseous pollutants WITHOUT PM2.5 or PM10 -> ineligible
        res_no_pm = evaluate_overall_cpcb_aqi({"NO2": s_no2, "SO2": s_so2, "CO": s_co})
        self.assertFalse(res_no_pm["official_eligible"])
        self.assertEqual(res_no_pm["official_status"], "missing_mandatory_particulate_pollutant")

    def test_observed_24h_sufficiency_and_forecast_proxy_separation(self) -> None:
        aq_db = self.cfg.storage["live_aq_db"]
        srv_db = self.cfg.storage["serving_db"]
        aq_db.parent.mkdir(parents=True, exist_ok=True)

        aq_conn = duckdb.connect(str(aq_db))
        try:
            init_live_aq_db(aq_conn)
            rows = []
            # site_5102 PM2.5: 16 valid hours (= 60.0 -> sub-index 100) + 1 NULL + 1 confirmed_invalid
            for h in range(16):
                ts = self.as_of - timedelta(hours=h)
                rows.append((build_observation_key("site_5102", "PM2.5", ts), "site_5102", "PM2.5", format_ist_timestamp(ts), 60.0, 60.0, "ug/m3", "openaq_v3", "unscreened", False, False, None, format_ist_timestamp(self.as_of), format_ist_timestamp(self.as_of), "r1", "11611", "12236426", format_ist_timestamp(ts), "IITM", "CPCB", "unresolved"))
            # site_5102 PM10: only 15 valid hours (< 16 -> insufficient!)
            for h in range(15):
                ts = self.as_of - timedelta(hours=h)
                rows.append((build_observation_key("site_5102", "PM10", ts), "site_5102", "PM10", format_ist_timestamp(ts), 175.0, 175.0, "ug/m3", "openaq_v3", "unscreened", False, False, None, format_ist_timestamp(self.as_of), format_ist_timestamp(self.as_of), "r1", "11611", "12236425", format_ist_timestamp(ts), "IITM", "CPCB", "unresolved"))
            aq_conn.executemany(
                "INSERT INTO aq_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                rows,
            )
        finally:
            aq_conn.close()

        obs = compute_observed_24h_aqi(self.cfg, as_of_ist=self.as_of)
        by_st = {r.station_id: r for r in obs}
        s5102 = by_st["site_5102"]
        self.assertEqual(s5102.input_type, "observed_24h_mean")
        self.assertFalse(s5102.is_official_cpcb_aqi)
        self.assertIsNone(s5102.official_aqi)
        self.assertEqual(s5102.pm25_hours_count, 16)
        self.assertEqual(s5102.pm25_sub_index, 100)
        self.assertEqual(s5102.pm10_hours_count, 15)
        self.assertIsNone(s5102.pm10_sub_index)  # < 16h excluded!
        self.assertEqual(s5102.aqi_scope, "single_pollutant_partial")
        self.assertEqual(s5102.dominant_particulate_pollutant, "PM2.5")

        # Seed serving predictions and verify forecast AQI proxy separation
        srv_conn = duckdb.connect(str(srv_db))
        try:
            init_serving_db(srv_conn)
            origin_str = format_ist_timestamp(self.as_of)
            valid24 = format_ist_timestamp(self.as_of + timedelta(hours=24))
            srv_conn.executemany(
                "INSERT INTO aq_predictions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                [
                    ("k1", "inf1", "f1", "site_5102", "PM2.5", 24, origin_str, valid24, 60.0, "ug/m3", "res_ctrl", "v1", "primary:res_ctrl", None, "wx1", "fresh", True, True, "[]", origin_str, "available", "moderate", "[]", None, None),
                    ("k2", "inf1", "f1", "site_5102", "PM10", 24, origin_str, valid24, 175.0, "ug/m3", "res_ctrl", "v1", "primary:res_ctrl", None, "wx1", "fresh", True, True, "[]", origin_str, "available", "moderate", "[]", None, None),
                ],
            )
            srv_conn.execute(
                "INSERT INTO inference_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                ["inf1", "f1", origin_str, "wx1", origin_str, 2, 2, 0, 2, 0, "success", None],
            )
        finally:
            srv_conn.close()

        fc = compute_forecast_experimental_aqi(self.cfg, inference_run_id="inf1")
        self.assertEqual(len(fc), 1)
        self.assertEqual(fc[0].input_type, "forecast_point_hour_proxy")
        self.assertEqual(fc[0].aqi_mode, "instantaneous_subindex_proxy")
        self.assertFalse(fc[0].is_official_cpcb_aqi)
        self.assertIsNone(fc[0].official_aqi)
        self.assertEqual(fc[0].pm_partial_sub_index_proxy, 150)
        self.assertEqual(fc[0].dominant_particulate_pollutant, "PM10")

        n_obs, n_fc = persist_aqi_results(self.cfg, observed_results=obs, forecast_results=fc)
        self.assertEqual((n_obs, n_fc), (3, 1))


if __name__ == "__main__":
    unittest.main()
