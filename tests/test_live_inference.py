import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np

from src.config import load_app_config
from src.contracts import IST, format_ist_timestamp
from src.features.live_features import init_live_features_db
from src.features.weather import WEATHER_RAW_COLS
from src.models.live_inference import (
    LiveInferenceError,
    load_verified_icon_artifacts,
    run_live_inference,
)
from src.models.model_utils import load_declared_feature_cols


class _DummyEstimator:
    def __init__(self, constant: float) -> None:
        self.constant = constant
        self.last_X_shape: tuple[int, int] | None = None

    def predict(self, X: np.ndarray) -> np.ndarray:
        self.last_X_shape = X.shape
        return np.full((X.shape[0],), self.constant, dtype=np.float64)


class LiveInferenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = Path(tempfile.mkdtemp(prefix="err_live_inf_test_"))
        self._config_dir = self._tmpdir / "config"
        shutil.copytree(Path("config"), self._config_dir)

        settings_path = self._config_dir / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["storage"]["live_features_db"] = str(self._tmpdir / "live" / "feat.duckdb")
        settings["storage"]["serving_db"] = str(self._tmpdir / "live" / "serving.duckdb")
        settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

        self.cfg = load_app_config(
            config_dir=self._config_dir,
            env={"ERR_ENV": "development"},
            use_dotenv=False,
            require_secrets=False,
            require_openaq_secret=False,
        )
        self.declared_cols = load_declared_feature_cols()
        self.origin_ist = datetime(2026, 12, 9, 14, 0, tzinfo=IST)

    def tearDown(self) -> None:
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def _seed_features(self, rows_spec: list[dict]) -> str:
        feat_db = self.cfg.storage["live_features_db"]
        feat_db.parent.mkdir(parents=True, exist_ok=True)
        conn = duckdb.connect(str(feat_db))
        try:
            init_live_features_db(conn, self.declared_cols)
            origin_str = format_ist_timestamp(self.origin_ist)
            gen_str = format_ist_timestamp(self.origin_ist)
            frun_id = "feat_run_1"
            tuples = []
            for spec in rows_spec:
                sid = spec["station_id"]
                param = spec["parameter_name"]
                h = int(spec["horizon_hours"])
                wx_run = spec.get("forecast_run_id", "wx_run_1")
                valid_str = format_ist_timestamp(self.origin_ist + timedelta(hours=h))
                feat_vals = []
                for c in self.declared_cols:
                    if c in spec.get("overrides", {}):
                        feat_vals.append(spec["overrides"][c])
                    elif c == "is_weekend":
                        feat_vals.append(False)
                    elif c in ("hour_ist", "day_of_week", "month", "season_code"):
                        feat_vals.append(1)
                    elif c in ("aq_roll_count_24h", "aq_roll_count_72h", "aq_roll_count_168h"):
                        feat_vals.append(int(spec.get("roll_count_168h", 168)))
                    else:
                        feat_vals.append(10.0)
                missing = [c for c, v in zip(self.declared_cols, feat_vals) if v is None]
                tuples.append(
                    (
                        f"{origin_str}|{sid}|{param}|{h}|{wx_run}",
                        frun_id,
                        1,
                        sid,
                        param,
                        h,
                        origin_str,
                        valid_str,
                        wx_run,
                        origin_str,
                        "grid_19.25_72.875",
                        19.25,
                        72.875,
                        "icon_global",
                        "open-meteo-forecast-live",
                        "openaq_v3",
                        "12236426",
                        spec.get("aq_freshness_status", "fresh"),
                        origin_str,
                        bool(spec.get("aq_roll_mean_168h_available", True)),
                        bool(spec.get("aq_history_sufficient", True)),
                        gen_str,
                        json.dumps(missing),
                        len(missing),
                        *feat_vals,
                    )
                )
            col_placeholders = ", ".join(["?"] * (24 + len(self.declared_cols)))
            conn.executemany(
                f"INSERT INTO live_model_features VALUES ({col_placeholders});",
                tuples,
            )
            conn.execute(
                "INSERT INTO live_feature_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                [
                    frun_id,
                    origin_str,
                    "wx_run_1",
                    gen_str,
                    json.dumps(["site_5102", "site_5106", "site_5399"]),
                    json.dumps([24, 48, 72]),
                    len(tuples),
                    len(tuples),
                    0,
                    "success",
                    None,
                ],
            )
            return frun_id
        finally:
            conn.close()

    def test_load_real_verified_icon_artifacts(self) -> None:
        artifacts = load_verified_icon_artifacts(self.cfg)
        self.assertEqual(len(artifacts), 12)
        for h in (24, 48, 72):
            for p in ("PM2.5", "PM10"):
                res_art = artifacts[("res_ctrl", h, p)]
                abs_art = artifacts[("abs_hgbr", h, p)]
                self.assertEqual(len(res_art.feature_cols), 38)
                self.assertNotIn("aq_roll_mean_168h", res_art.feature_cols)
                self.assertEqual(len(abs_art.feature_cols), 39)
                self.assertEqual(res_art.station_encoding["site_5102"], 0)
                self.assertEqual(res_art.station_encoding["site_5106"], 1)
                self.assertEqual(res_art.station_encoding["site_5399"], 2)
                self.assertTrue(hasattr(res_art.estimator, "predict"))
                self.assertTrue(hasattr(abs_art.estimator, "predict"))

    def test_routing_reconstruction_fallbacks_unavailable_and_idempotency(self) -> None:
        real_artifacts = load_verified_icon_artifacts(self.cfg)
        # Swap estimators with deterministic dummy estimators to verify exact residual vs absolute math
        patched = {}
        for k, art in real_artifacts.items():
            const = 5.0 if k[0] == "res_ctrl" else 42.0
            patched[k] = type(art)(
                model_family=art.model_family,
                horizon_hours=art.horizon_hours,
                parameter_name=art.parameter_name,
                model_path=art.model_path,
                model_sha256=art.model_sha256,
                feature_cols=art.feature_cols,
                station_encoding=art.station_encoding,
                estimator=_DummyEstimator(const),
            )

        all_wx_none = {c: None for c in WEATHER_RAW_COLS}
        frun_id = self._seed_features(
            [
                # 1. 24h fresh -> res_ctrl primary (10.0 + 5.0 = 15.0)
                {"station_id": "site_5102", "parameter_name": "PM2.5", "horizon_hours": 24, "overrides": {"aq_roll_mean_168h": 10.0}},
                # 2. 48h fresh -> rolling_mean_168h primary (10.0) + shadow res_ctrl (15.0)
                {"station_id": "site_5102", "parameter_name": "PM2.5", "horizon_hours": 48, "overrides": {"aq_roll_mean_168h": 10.0}},
                # 3. 72h missing 168h ref -> abs_hgbr fallback (42.0, reliability='low')
                {"station_id": "site_5102", "parameter_name": "PM10", "horizon_hours": 72, "aq_roll_mean_168h_available": False, "overrides": {"aq_roll_mean_168h": None}},
                # 4. 24h all weather missing -> missing_weather_fallback rolling_mean_168h (10.0, reliability='low')
                {"station_id": "site_5102", "parameter_name": "PM10", "horizon_hours": 24, "overrides": {"aq_roll_mean_168h": 10.0, **all_wx_none}},
                # 5. Disabled site_5106 -> unavailable
                {"station_id": "site_5106", "parameter_name": "PM2.5", "horizon_hours": 24, "aq_freshness_status": "disabled", "aq_roll_mean_168h_available": False, "aq_history_sufficient": False, "roll_count_168h": 0, "overrides": {"aq_roll_mean_168h": None}},
                # 6. Stale site_5399 -> unavailable
                {"station_id": "site_5399", "parameter_name": "PM2.5", "horizon_hours": 24, "aq_freshness_status": "stale", "aq_roll_mean_168h_available": False, "aq_history_sufficient": False, "roll_count_168h": 0, "overrides": {"aq_roll_mean_168h": None}},
            ]
        )

        res1 = run_live_inference(
            self.cfg, feature_run_id=frun_id, artifacts=patched, now_ist=self.origin_ist
        )
        self.assertEqual(res1.rows_evaluated, 6)
        self.assertEqual(res1.available_predictions, 4)
        self.assertEqual(res1.unavailable_predictions, 2)
        self.assertEqual(res1.rows_inserted, 6)
        self.assertEqual(res1.rows_updated, 0)

        # Idempotent re-run
        res2 = run_live_inference(
            self.cfg, feature_run_id=frun_id, artifacts=patched, now_ist=self.origin_ist
        )
        self.assertEqual(res2.rows_inserted, 0)
        self.assertEqual(res2.rows_updated, 6)

        conn = duckdb.connect(str(self.cfg.storage["serving_db"]))
        try:
            preds = {
                (r[0], r[1], r[2]): r[3:]
                for r in conn.execute(
                    """
                    SELECT station_id, parameter_name, horizon_hours,
                           prediction_value, model_id, routing_decision, fallback_used,
                           availability_status, reliability_tier, shadow_model_id, shadow_prediction_value
                    FROM aq_predictions;
                    """
                ).fetchall()
            }
            # 24h res_ctrl
            p1 = preds[("site_5102", "PM2.5", 24)]
            self.assertAlmostEqual(p1[0], 15.0)
            self.assertEqual(p1[1], "res_ctrl")
            self.assertEqual(p1[5], "high")

            # 48h rolling_mean_168h + shadow res_ctrl
            p2 = preds[("site_5102", "PM2.5", 48)]
            self.assertAlmostEqual(p2[0], 10.0)
            self.assertEqual(p2[1], "rolling_mean_168h")
            self.assertEqual(p2[6], "res_ctrl")
            self.assertAlmostEqual(p2[7], 15.0)

            # 72h missing 168h ref -> abs_hgbr fallback
            p3 = preds[("site_5102", "PM10", 72)]
            self.assertAlmostEqual(p3[0], 42.0)
            self.assertEqual(p3[1], "abs_hgbr")
            self.assertEqual(p3[3], "abs_hgbr")
            self.assertEqual(p3[5], "low")

            # 24h all weather missing -> rolling_mean_168h fallback
            p4 = preds[("site_5102", "PM10", 24)]
            self.assertAlmostEqual(p4[0], 10.0)
            self.assertEqual(p4[1], "rolling_mean_168h")
            self.assertEqual(p4[3], "rolling_mean_168h")
            self.assertEqual(p4[5], "low")

            # Disabled & stale -> unavailable
            for sid in ("site_5106", "site_5399"):
                pu = preds[(sid, "PM2.5", 24)]
                self.assertIsNone(pu[0])
                self.assertEqual(pu[1], "unavailable")
                self.assertEqual(pu[4], "unavailable")
                self.assertEqual(pu[5], "unavailable")
        finally:
            conn.close()

    def test_mixed_forecast_runs_rejected(self) -> None:
        frun_id = self._seed_features(
            [
                {"station_id": "site_5102", "parameter_name": "PM2.5", "horizon_hours": 24, "forecast_run_id": "wx_a"},
                {"station_id": "site_5102", "parameter_name": "PM2.5", "horizon_hours": 48, "forecast_run_id": "wx_b"},
            ]
        )
        with self.assertRaises(LiveInferenceError):
            run_live_inference(
                self.cfg,
                feature_run_id=frun_id,
                artifacts=load_verified_icon_artifacts(self.cfg),
                now_ist=self.origin_ist,
            )


if __name__ == "__main__":
    unittest.main()
