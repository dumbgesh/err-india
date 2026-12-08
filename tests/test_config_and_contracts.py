import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.config import ConfigValidationError, load_app_config
from src.contracts import (
    AQObservationRecord,
    ContractValidationError,
    IST,
    PredictionRecord,
    WeatherForecastRecord,
    format_ist_timestamp,
    parse_ist_timestamp,
)

UTC = timezone.utc


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = Path(tempfile.mkdtemp(prefix="err_cfg_test_"))
        self._config_dir = self._tmpdir / "config"
        shutil.copytree(Path("config"), self._config_dir)

    def tearDown(self) -> None:
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def test_load_valid_config_with_env_secret(self) -> None:
        cfg = load_app_config(
            config_dir=self._config_dir,
            env={
                "ERR_ENV": "staging",
                "ERR_LOG_LEVEL": "debug",
                "XKDR_API_KEY": "valid-test-key-12345",
            },
            use_dotenv=False,
            require_secrets=True,
        )
        self.assertEqual(cfg.app_env, "staging")
        self.assertEqual(cfg.logging["level"], "DEBUG")
        self.assertEqual(cfg.timezone, "Asia/Kolkata")
        self.assertEqual(cfg.xkdr_api_key, "valid-test-key-12345")
        self.assertEqual(len(cfg.stations), 3)

        station = cfg.get_station("site_5106")
        self.assertEqual(station.station_id, "site_5106")
        self.assertEqual(station.icon_grid_id, "grid_19.125_72.875")

    def test_missing_or_placeholder_secret_raises(self) -> None:
        for bad_env in [
            {"ERR_ENV": "development"},
            {"ERR_ENV": "development", "XKDR_API_KEY": ""},
            {"ERR_ENV": "development", "XKDR_API_KEY": "your_api_key_here"},
        ]:
            with self.assertRaises(ConfigValidationError):
                load_app_config(
                    config_dir=self._config_dir,
                    env=bad_env,
                    use_dotenv=False,
                    require_secrets=True,
                )

    def test_allow_missing_secret_when_not_required(self) -> None:
        cfg = load_app_config(
            config_dir=self._config_dir,
            env={"ERR_ENV": "development"},
            use_dotenv=False,
            require_secrets=False,
        )
        self.assertIsNone(cfg.xkdr_api_key)

    def test_unknown_station_raises(self) -> None:
        cfg = load_app_config(
            config_dir=self._config_dir,
            env={"XKDR_API_KEY": "valid-test-key-12345"},
            use_dotenv=False,
            require_secrets=True,
        )
        with self.assertRaises(ConfigValidationError):
            cfg.get_station("site_9999")

    def test_invalid_freshness_threshold_raises(self) -> None:
        settings_path = self._config_dir / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["freshness_thresholds"]["aq_stale_after_hours"] = 0
        settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

        with self.assertRaises(ConfigValidationError):
            load_app_config(
                config_dir=self._config_dir,
                env={"XKDR_API_KEY": "valid-test-key-12345"},
                use_dotenv=False,
                require_secrets=True,
            )

    def test_invalid_routing_policy_raises(self) -> None:
        routing_path = self._config_dir / "routing_policy.json"
        routing = json.loads(routing_path.read_text(encoding="utf-8"))
        routing["routes"][0]["horizon_hours"] = 96
        routing_path.write_text(json.dumps(routing, indent=2), encoding="utf-8")

        with self.assertRaises(ConfigValidationError):
            load_app_config(
                config_dir=self._config_dir,
                env={"XKDR_API_KEY": "valid-test-key-12345"},
                use_dotenv=False,
                require_secrets=True,
            )


class ContractTests(unittest.TestCase):
    def test_ist_timestamp_parsing_and_formatting(self) -> None:
        utc_dt = datetime(2026, 5, 1, 0, 30, tzinfo=UTC)
        parsed = parse_ist_timestamp(utc_dt)
        self.assertEqual(parsed.tzinfo, IST)
        self.assertEqual(parsed.hour, 6)
        self.assertEqual(parsed.minute, 0)
        self.assertEqual(format_ist_timestamp(parsed), "2026-05-01T06:00:00+05:30")

        # Naive timestamps are rejected by default
        with self.assertRaises(ContractValidationError):
            parse_ist_timestamp("2026-05-01T06:00:00")
        with self.assertRaises(ContractValidationError):
            parse_ist_timestamp(datetime(2026, 5, 1, 6, 0))

        # Naive timestamps accepted only when assume_ist=True
        assumed = parse_ist_timestamp("2026-05-01T06:00:00", assume_ist=True)
        self.assertEqual(assumed.tzinfo, IST)
        self.assertEqual(assumed.hour, 6)

    def test_aq_observation_record_preserves_none_and_roundtrips(self) -> None:
        ts_ist = datetime(2026, 5, 1, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        ingested_utc = datetime(2026, 5, 1, 4, 35, tzinfo=UTC)
        rec = AQObservationRecord(
            station_id="site_5106",
            parameter_name="PM2.5",
            valid_timestamp_ist=ts_ist,
            value=None,
            unit="ug/m3",
            source="xkdr",
            ingested_at_ist=ingested_utc,
            qa_category="unscreened",
            is_training_target_valid=False,
            is_primary_training_eligible=False,
        )
        self.assertIsNone(rec.value)
        self.assertEqual(rec.ingested_at_ist.tzinfo, IST)
        self.assertEqual(rec.ingested_at_ist.hour, 10)
        self.assertEqual(rec.ingested_at_ist.minute, 5)

        payload = rec.to_dict()
        restored = AQObservationRecord.from_dict(payload)
        self.assertEqual(restored, rec)

    def test_aq_observation_validation_rejects_bad_unit_and_parameter(self) -> None:
        ts = datetime(2026, 5, 1, 10, 0, tzinfo=IST)
        with self.assertRaises(ContractValidationError):
            AQObservationRecord(
                station_id="site_5106",
                parameter_name="O3",
                valid_timestamp_ist=ts,
                value=12.3,
                unit="ug/m3",
                source="xkdr",
                ingested_at_ist=ts,
            )
        with self.assertRaises(ContractValidationError):
            AQObservationRecord(
                station_id="site_5106",
                parameter_name="PM2.5",
                valid_timestamp_ist=ts,
                value=12.3,
                unit="ppb",
                source="xkdr",
                ingested_at_ist=ts,
            )

    def test_weather_forecast_record_preserves_missing_variables_and_roundtrips(self) -> None:
        ts = datetime(2026, 5, 1, 12, 0, tzinfo=IST)
        rec = WeatherForecastRecord(
            station_id="site_5106",
            grid_id="grid_19.125_72.875",
            grid_lat=19.125,
            grid_lon=72.875,
            valid_timestamp_ist=ts,
            forecast_run_id="icon_2026-05-01T00Z",
            fetched_at_ist=ts,
            lead_hours_nominal=24,
            model="icon_global",
            source="open_meteo_forecast",
            temperature_2m=31.5,
            relative_humidity_2m=68.0,
            surface_pressure=1008.2,
            precipitation=None,
            wind_speed_10m=12.0,
            wind_direction_10m=270.0,
            cloud_cover=40.0,
            missing_variables=("precipitation",),
        )
        self.assertIsNone(rec.precipitation)
        payload = rec.to_dict()
        restored = WeatherForecastRecord.from_dict(payload)
        self.assertEqual(restored, rec)

    def test_weather_forecast_validation_rejects_invalid_run_or_lead(self) -> None:
        ts = datetime(2026, 5, 1, 12, 0, tzinfo=IST)
        with self.assertRaises(ContractValidationError):
            WeatherForecastRecord(
                station_id="site_5106",
                grid_id="grid_19.125_72.875",
                grid_lat=19.125,
                grid_lon=72.875,
                valid_timestamp_ist=ts,
                forecast_run_id="",
                fetched_at_ist=ts,
                lead_hours_nominal=24,
                model="icon_global",
                source="open_meteo_forecast",
            )
        with self.assertRaises(ContractValidationError):
            WeatherForecastRecord(
                station_id="site_5106",
                grid_id="grid_19.125_72.875",
                grid_lat=19.125,
                grid_lon=72.875,
                valid_timestamp_ist=ts,
                forecast_run_id="icon_2026-05-01T00Z",
                fetched_at_ist=ts,
                lead_hours_nominal=-1,
                model="icon_global",
                source="open_meteo_forecast",
            )

    def test_prediction_record_provenance_and_roundtrip(self) -> None:
        ts = datetime(2026, 5, 2, 12, 0, tzinfo=IST)
        gen = datetime(2026, 5, 1, 12, 5, tzinfo=IST)
        rec = PredictionRecord(
            station_id="site_5399",
            parameter_name="PM10",
            horizon_hours=48,
            valid_timestamp_ist=ts,
            prediction_value=84.2,
            unit="ug/m3",
            model_id="rolling_mean_168h",
            model_version="v1_frozen_baseline",
            source_weather_run_id="icon_2026-05-01T00Z",
            aq_roll_mean_168h_available=True,
            fallback_used=False,
            generated_at_ist=gen,
            reliability_tier="low",
            reliability_reasons=("icon_48h_baseline_preferred",),
        )
        payload = rec.to_dict()
        restored = PredictionRecord.from_dict(payload)
        self.assertEqual(restored, rec)

    def test_prediction_record_rejects_invalid_horizon_or_tier(self) -> None:
        ts = datetime(2026, 5, 2, 12, 0, tzinfo=IST)
        with self.assertRaises(ContractValidationError):
            PredictionRecord(
                station_id="site_5399",
                parameter_name="PM10",
                horizon_hours=36,
                valid_timestamp_ist=ts,
                prediction_value=84.2,
                unit="ug/m3",
                model_id="rolling_mean_168h",
                model_version="v1",
                source_weather_run_id="icon_2026-05-01T00Z",
                aq_roll_mean_168h_available=True,
                fallback_used=False,
                generated_at_ist=ts,
                reliability_tier="low",
            )
        with self.assertRaises(ContractValidationError):
            PredictionRecord(
                station_id="site_5399",
                parameter_name="PM10",
                horizon_hours=24,
                valid_timestamp_ist=ts,
                prediction_value=84.2,
                unit="ug/m3",
                model_id="res_ctrl",
                model_version="v1",
                source_weather_run_id="icon_2026-05-01T00Z",
                aq_roll_mean_168h_available=True,
                fallback_used=False,
                generated_at_ist=ts,
                reliability_tier="unknown_tier",
            )


if __name__ == "__main__":
    unittest.main()
