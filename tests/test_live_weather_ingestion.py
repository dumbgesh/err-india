import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import requests

from src.config import load_app_config
from src.contracts import IST
from src.ingestion.live_weather_ingest import (
    CrossRunMixError,
    EXPECTED_HOURLY_UNITS,
    SCHEMA_VERSION,
    assert_single_forecast_run,
    extract_unique_icon_grids,
    ingest_live_weather,
    query_single_run_grid_series,
)


class _MockResponse:
    def __init__(
        self,
        status_code: int,
        payload: Any = None,
        headers: dict[str, str] | None = None,
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text

    def json(self) -> Any:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _MockSession:
    def __init__(self, handler) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, params=None, timeout=None):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        return self._handler(url, params, timeout, len(self.calls))

    def close(self) -> None:
        pass


def _build_open_meteo_payload(
    lat: float,
    lon: float,
    start_ist: datetime,
    hours: int = 96,
    null_precip_at: int | None = None,
    omit_cloud_cover: bool = False,
    oob_temp_at: int | None = None,
) -> dict[str, Any]:
    times = [(start_ist + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(hours)]
    hourly: dict[str, Any] = {"time": times}
    hourly["temperature_2m"] = [
        55.0 if oob_temp_at == i else 26.5 for i in range(hours)
    ]
    hourly["relative_humidity_2m"] = [70.0 for _ in range(hours)]
    hourly["wind_speed_10m"] = [8.5 for _ in range(hours)]
    hourly["wind_direction_10m"] = [250.0 for _ in range(hours)]
    hourly["precipitation"] = [
        None if null_precip_at == i else 0.0 for i in range(hours)
    ]
    hourly["surface_pressure"] = [1008.0 for _ in range(hours)]
    if not omit_cloud_cover:
        hourly["cloud_cover"] = [25.0 for _ in range(hours)]

    return {
        "latitude": lat - 0.005,
        "longitude": lon - 0.01,
        "utc_offset_seconds": 19800,
        "timezone": "Asia/Kolkata",
        "hourly_units": dict(EXPECTED_HOURLY_UNITS),
        "hourly": hourly,
    }


class LiveWeatherIngestionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = Path(tempfile.mkdtemp(prefix="err_live_wx_test_"))
        self._config_dir = self._tmpdir / "config"
        shutil.copytree(Path("config"), self._config_dir)

        settings_path = self._config_dir / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["storage"]["live_weather_db"] = str(self._tmpdir / "live" / "wx.duckdb")
        settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

        self.cfg = load_app_config(
            config_dir=self._config_dir,
            env={"ERR_ENV": "development"},
            use_dotenv=False,
            require_secrets=False,
            require_openaq_secret=False,
        )
        self.now_ist = datetime(2026, 12, 9, 13, 0, tzinfo=IST)
        self.start_ist = datetime(2026, 12, 9, 0, 0)

    def tearDown(self) -> None:
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def test_unique_grid_deduplication_and_historical_isolation(self) -> None:
        grids = extract_unique_icon_grids(self.cfg)
        self.assertEqual(len(grids), 2)
        self.assertEqual(grids[0].grid_id, "grid_19.125_72.875")
        self.assertEqual(grids[0].station_ids, ("site_5106", "site_5399"))
        self.assertEqual(grids[1].grid_id, "grid_19.25_72.875")
        self.assertEqual(grids[1].station_ids, ("site_5102",))

        db_path = self.cfg.storage["live_weather_db"]
        self.assertNotIn("weather_historical", str(db_path))
        self.assertNotIn("weather_forecasts_archive", str(db_path))

    def test_successful_ingestion_null_oob_and_idempotency(self) -> None:
        def handler(_url, params, _timeout, _call_idx):
            lat = float(params["latitude"])
            lon = float(params["longitude"])
            if abs(lat - 19.125) < 1e-6:
                return _MockResponse(
                    200,
                    _build_open_meteo_payload(
                        lat, lon, self.start_ist, hours=96, null_precip_at=0, oob_temp_at=1
                    ),
                )
            return _MockResponse(
                200, _build_open_meteo_payload(lat, lon, self.start_ist, hours=96)
            )

        session = _MockSession(handler)
        first = ingest_live_weather(
            self.cfg,
            forecast_run_id="icon_global_20261209T130000_ist",
            session=session,
            now_ist=self.now_ist,
        )
        # Shared grid deduplication: exactly 2 API calls for 3 stations
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(first.grids_succeeded, ("grid_19.125_72.875", "grid_19.25_72.875"))
        self.assertEqual(first.rows_inserted, 192)
        self.assertEqual(first.rows_updated, 0)
        # 1 null precip cell => partial_success / incomplete
        self.assertEqual(first.missing_variables_count, 1)
        self.assertTrue(first.incomplete)
        self.assertEqual(first.response_status, "partial_success")

        # Second run with same forecast_run_id must be 100% idempotent
        second = ingest_live_weather(
            self.cfg,
            forecast_run_id="icon_global_20261209T130000_ist",
            session=session,
            now_ist=self.now_ist,
        )
        self.assertEqual(second.rows_inserted, 0)
        self.assertEqual(second.rows_updated, 192)

        conn = duckdb.connect(str(self.cfg.storage["live_weather_db"]))
        try:
            ver = conn.execute(
                "SELECT schema_version FROM schema_metadata WHERE component = 'live_weather_ingestion';"
            ).fetchone()[0]
            self.assertEqual(ver, SCHEMA_VERSION)

            total = conn.execute("SELECT COUNT(*) FROM icon_grid_forecasts;").fetchone()[0]
            self.assertEqual(total, 192)

            # Check NULL precipitation preserved, issue_time_ist is NULL, IST normalized
            row0 = conn.execute(
                """
                SELECT valid_timestamp_ist, issue_time_ist, precipitation, missing_variables_json
                FROM icon_grid_forecasts
                WHERE grid_id = 'grid_19.125_72.875'
                ORDER BY valid_timestamp_ist ASC LIMIT 1;
                """
            ).fetchone()
            self.assertEqual(row0[0], "2026-12-09T00:00:00+05:30")
            self.assertIsNone(row0[1])
            self.assertIsNone(row0[2])
            self.assertEqual(json.loads(row0[3]), ["precipitation"])

            # Check OOB temperature flagged
            row1 = conn.execute(
                """
                SELECT oob_variables_json FROM icon_grid_forecasts
                WHERE grid_id = 'grid_19.125_72.875'
                ORDER BY valid_timestamp_ist ASC LIMIT 1 OFFSET 1;
                """
            ).fetchone()
            self.assertEqual(json.loads(row1[0]), ["temperature_2m"])

            # Check station mapping table covers all 3 stations
            mappings = dict(
                conn.execute("SELECT station_id, grid_id FROM weather_grid_mappings;").fetchall()
            )
            self.assertEqual(
                mappings,
                {
                    "site_5102": "grid_19.25_72.875",
                    "site_5106": "grid_19.125_72.875",
                    "site_5399": "grid_19.125_72.875",
                },
            )
        finally:
            conn.close()

    def test_clean_full_run_and_cross_run_mixing_guard(self) -> None:
        session = _MockSession(
            lambda _u, p, _t, _i: _MockResponse(
                200, _build_open_meteo_payload(float(p["latitude"]), float(p["longitude"]), self.start_ist, hours=96)
            )
        )
        run1 = ingest_live_weather(
            self.cfg,
            forecast_run_id="run_a",
            session=session,
            now_ist=self.now_ist,
        )
        self.assertEqual(run1.response_status, "success")
        self.assertFalse(run1.incomplete)

        ingest_live_weather(
            self.cfg,
            forecast_run_id="run_b",
            session=session,
            now_ist=self.now_ist + timedelta(hours=6),
        )

        conn = duckdb.connect(str(self.cfg.storage["live_weather_db"]))
        try:
            series_a = query_single_run_grid_series(
                conn, grid_id="grid_19.125_72.875", forecast_run_id="run_a"
            )
            self.assertEqual(len(series_a), 96)
            self.assertEqual(assert_single_forecast_run(series_a), "run_a")

            series_b = query_single_run_grid_series(
                conn, grid_id="grid_19.125_72.875", forecast_run_id="run_b"
            )
            with self.assertRaises(CrossRunMixError):
                assert_single_forecast_run(series_a[:2] + series_b[:2])
        finally:
            conn.close()

    def test_incomplete_horizon_or_missing_variable_marked_partial(self) -> None:
        session = _MockSession(
            lambda _u, p, _t, _i: _MockResponse(
                200,
                _build_open_meteo_payload(
                    float(p["latitude"]),
                    float(p["longitude"]),
                    self.start_ist,
                    hours=48,
                    omit_cloud_cover=True,
                ),
            )
        )
        res = ingest_live_weather(self.cfg, session=session, now_ist=self.now_ist)
        self.assertEqual(res.response_status, "partial_success")
        self.assertTrue(res.incomplete)
        for gs in res.grid_summaries:
            self.assertEqual(gs.availability_status, "partial")
            self.assertEqual(gs.hours_count, 48)
            self.assertIn("cloud_cover", gs.missing_variables)

    def test_retry_recovery_and_partial_grid_failure(self) -> None:
        sleeps: list[float] = []

        def handler(_url, params, _timeout, call_idx):
            lat = float(params["latitude"])
            if abs(lat - 19.125) < 1e-6:
                if call_idx == 1:
                    return _MockResponse(429, headers={"Retry-After": "1"}, text="rate limited")
                if call_idx == 2:
                    raise requests.exceptions.Timeout("read timed out")
                return _MockResponse(
                    200, _build_open_meteo_payload(lat, float(params["longitude"]), self.start_ist, hours=96)
                )
            return _MockResponse(503, text="service unavailable")

        session = _MockSession(handler)
        res = ingest_live_weather(
            self.cfg,
            session=session,
            max_retries=2,
            retry_backoff_sec=0.5,
            sleep_fn=sleeps.append,
            now_ist=self.now_ist,
        )
        self.assertEqual(sleeps, [1.0, 1.0, 0.5, 1.0])
        self.assertEqual(res.response_status, "partial_success")
        self.assertEqual(res.grids_succeeded, ("grid_19.125_72.875",))
        self.assertEqual(res.missing_grids, ("grid_19.25_72.875",))
        self.assertIn("HTTP 503", res.error_message or "")

    def test_bad_unit_or_timezone_fails_grid(self) -> None:
        bad_payload = _build_open_meteo_payload(19.125, 72.875, self.start_ist, hours=24)
        bad_payload["hourly_units"]["temperature_2m"] = "°F"
        session = _MockSession(lambda *_args: _MockResponse(200, bad_payload))

        res = ingest_live_weather(self.cfg, session=session, now_ist=self.now_ist)
        self.assertEqual(res.response_status, "failed")
        self.assertEqual(res.rows_inserted, 0)
        self.assertIn("Unexpected unit", res.error_message or "")


if __name__ == "__main__":
    unittest.main()
