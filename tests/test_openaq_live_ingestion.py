import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb

from src.config import ConfigValidationError, load_app_config
from src.contracts import IST
from src.ingestion.openaq_live_ingest import (
    ingest_openaq_live_aq,
    normalize_openaq_parameter,
    normalize_openaq_unit,
)

UTC = timezone.utc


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

    def get(self, url: str, headers=None, params=None, timeout=None):
        self.calls.append(
            {"url": url, "headers": headers, "params": params, "timeout": timeout}
        )
        return self._handler(url, headers, params, timeout, len(self.calls))

    def close(self) -> None:
        pass


def _openaq_row(
    dt_utc: datetime,
    value: float | None,
    param: str = "pm25",
    units: str = "µg/m³",
    use_local_only: bool = False,
) -> dict[str, Any]:
    dt_from = (
        {"local": dt_utc.astimezone(IST).isoformat()}
        if use_local_only
        else {"utc": dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "local": dt_utc.astimezone(IST).isoformat()}
    )
    return {
        "value": value,
        "parameter": {"name": param, "units": units},
        "period": {"datetimeFrom": dt_from},
    }


class OpenAQLiveIngestionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = Path(tempfile.mkdtemp(prefix="err_openaq_test_"))
        self._config_dir = self._tmpdir / "config"
        shutil.copytree(Path("config"), self._config_dir)

        settings_path = self._config_dir / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["storage"]["live_aq_db"] = str(self._tmpdir / "live" / "aq.duckdb")
        settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

        self.cfg = load_app_config(
            config_dir=self._config_dir,
            env={
                "ERR_ENV": "development",
                "OPENAQ_API_KEY": "test-openaq-key-not-real",
            },
            use_dotenv=False,
            require_secrets=False,
            require_openaq_secret=True,
        )
        self.now_ist = datetime(2026, 12, 9, 10, 0, tzinfo=IST)

    def tearDown(self) -> None:
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def test_openaq_auth_config_validation_and_header(self) -> None:
        for bad_env in [
            {"ERR_ENV": "development"},
            {"ERR_ENV": "development", "OPENAQ_API_KEY": "your_openaq_api_key_here"},
        ]:
            with self.assertRaises(ConfigValidationError):
                load_app_config(
                    config_dir=self._config_dir,
                    env=bad_env,
                    use_dotenv=False,
                    require_secrets=False,
                    require_openaq_secret=True,
                )

        self.assertEqual(self.cfg.get_station("site_5102").openaq.sensors["PM2.5"], 12236426)
        self.assertEqual(self.cfg.get_station("site_5102").openaq.sensors["PM10"], 12236425)
        self.assertEqual(self.cfg.get_station("site_5399").openaq.sensors["PM2.5"], 12442196)
        self.assertEqual(self.cfg.get_station("site_5399").openaq.sensors["PM10"], 12442195)
        self.assertFalse(self.cfg.get_station("site_5106").openaq.enabled)

    def test_parameter_and_unit_normalization(self) -> None:
        self.assertEqual(normalize_openaq_parameter("pm25"), "PM2.5")
        self.assertEqual(normalize_openaq_parameter("pm10"), "PM10")
        self.assertEqual(normalize_openaq_unit("µg/m³"), "ug/m3")
        self.assertEqual(normalize_openaq_unit("ug/m3"), "ug/m3")

    def test_fresh_and_stale_sensors_site_5106_disabled_and_provenance(self) -> None:
        fresh_utc = (self.now_ist - timedelta(hours=2)).astimezone(UTC)
        stale_utc = (self.now_ist - timedelta(hours=15)).astimezone(UTC)

        def handler(url, headers, _params, _timeout, _call_idx):
            self.assertEqual(headers.get("X-API-Key"), "test-openaq-key-not-real")
            # site_5106 sensors (12235851, 12235850) must never be queried
            self.assertNotIn("12235851", url)
            self.assertNotIn("12235850", url)
            if "/12236426/" in url:
                return _MockResponse(
                    200,
                    {
                        "results": [
                            _openaq_row(fresh_utc, 44.2, "pm25", "µg/m³"),
                            _openaq_row(fresh_utc - timedelta(hours=1), None, "pm25", "µg/m³", use_local_only=True),
                        ]
                    },
                )
            if "/12236425/" in url:
                return _MockResponse(
                    200,
                    {"results": [_openaq_row(fresh_utc, 95.0, "pm10", "ug/m3")]},
                )
            if "/12442196/" in url:
                return _MockResponse(
                    200,
                    {"results": [_openaq_row(stale_utc, 31.0, "pm25", "µg/m³")]},
                )
            if "/12442195/" in url:
                return _MockResponse(
                    200,
                    {"results": [_openaq_row(stale_utc, 78.0, "pm10", "µg/m³")]},
                )
            raise AssertionError(f"Unexpected URL: {url}")

        session = _MockSession(handler)
        res = ingest_openaq_live_aq(self.cfg, session=session, now_ist=self.now_ist)

        self.assertEqual(res.response_status, "partial_success")
        self.assertFalse(res.station_coverage_complete)
        self.assertEqual(res.stations_observed, ("site_5102",))
        self.assertEqual(res.disabled_stations, ("site_5106",))
        self.assertEqual(res.stale_stations, ("site_5399",))
        self.assertEqual(res.missing_stations, ("site_5106", "site_5399"))
        # site_5102 accepted 3 rows (including 1 NULL); site_5399's 2 stale rows excluded
        self.assertEqual(res.records_accepted, 3)
        self.assertEqual(res.records_inserted, 3)

        conn = duckdb.connect(str(self.cfg.storage["live_aq_db"]))
        try:
            # Verify NULL preserved and provenance stored for site_5102
            null_row = conn.execute(
                """
                SELECT value, unit, source, source_location_id, source_sensor_id,
                       source_owner, source_provider, license_status
                FROM aq_observations
                WHERE station_id = 'site_5102' AND value IS NULL;
                """
            ).fetchone()
            self.assertIsNotNone(null_row)
            self.assertIsNone(null_row[0])
            self.assertEqual(null_row[1], "ug/m3")
            self.assertEqual(null_row[2], "openaq_v3")
            self.assertEqual(null_row[3], "11611")
            self.assertEqual(null_row[4], "12236426")
            self.assertEqual(null_row[5], "Indian Institute of Tropical Meteorology")
            self.assertEqual(null_row[6], "CPCB")
            self.assertEqual(null_row[7], "unresolved_null_in_api_metadata")

            # Verify no rows exist for disabled site_5106 or stale site_5399
            non_fresh_count = conn.execute(
                "SELECT COUNT(*) FROM aq_observations WHERE station_id IN ('site_5106', 'site_5399');"
            ).fetchone()[0]
            self.assertEqual(non_fresh_count, 0)

            # Verify per-sensor freshness statuses
            freshness = dict(
                conn.execute(
                    "SELECT sensor_key, freshness_status FROM aq_sensor_freshness;"
                ).fetchall()
            )
            self.assertEqual(freshness["openaq_v3|site_5102|PM2.5"], "fresh")
            self.assertEqual(freshness["openaq_v3|site_5399|PM2.5"], "stale")
            self.assertEqual(freshness["openaq_v3|site_5106|PM2.5"], "disabled")
        finally:
            conn.close()

    def test_validation_rejects_bad_unit_parameter_naive_ts_and_bad_value(self) -> None:
        fresh_utc = (self.now_ist - timedelta(hours=1)).astimezone(UTC)

        def handler(url, _headers, _params, _timeout, _call_idx):
            if "/12236426/" in url:
                return _MockResponse(
                    200,
                    {
                        "results": [
                            _openaq_row(fresh_utc, 10.0, "pm25", "ppm"),
                            _openaq_row(fresh_utc, 10.0, "o3", "µg/m³"),
                            {
                                "value": 10.0,
                                "parameter": {"name": "pm25", "units": "µg/m³"},
                                "period": {"datetimeFrom": {"local": "2026-12-09T09:00:00"}},
                            },
                            _openaq_row(fresh_utc, "bad_num", "pm25", "µg/m³"),
                        ]
                    },
                )
            return _MockResponse(200, {"results": []})

        session = _MockSession(handler)
        res = ingest_openaq_live_aq(
            self.cfg, station_ids=["site_5102"], session=session, now_ist=self.now_ist
        )
        self.assertEqual(res.records_accepted, 0)
        self.assertEqual(res.records_rejected, 4)

        conn = duckdb.connect(str(self.cfg.storage["live_aq_db"]))
        try:
            reasons = [
                r[0]
                for r in conn.execute(
                    "SELECT rejection_reason FROM aq_ingestion_rejections WHERE run_id = ?;",
                    [res.run_id],
                ).fetchall()
            ]
            self.assertEqual(len(reasons), 4)
            self.assertTrue(any("unit" in r for r in reasons))
            self.assertTrue(any("Parameter mismatch" in r or "Unsupported OpenAQ parameter" in r for r in reasons))
            self.assertTrue(any("invalid_timestamp" in r for r in reasons))
            self.assertTrue(any("Non-numeric" in r for r in reasons))
        finally:
            conn.close()

    def test_pagination_duplicates_and_idempotent_ingestion(self) -> None:
        fresh_utc = (self.now_ist - timedelta(hours=1)).astimezone(UTC)

        def handler(url, _headers, params, _timeout, _call_idx):
            if "/12236426/" in url:
                if params["page"] == 1:
                    return _MockResponse(
                        200,
                        {
                            "results": [
                                _openaq_row(fresh_utc, 20.0, "pm25", "µg/m³"),
                                _openaq_row(fresh_utc, 21.0, "pm25", "µg/m³"),
                            ]
                        },
                    )
                return _MockResponse(
                    200,
                    {"results": [_openaq_row(fresh_utc - timedelta(hours=1), 19.0, "pm25", "µg/m³")]},
                )
            return _MockResponse(
                200, {"results": [_openaq_row(fresh_utc, 50.0, "pm10", "µg/m³")]}
            )

        session = _MockSession(handler)
        first = ingest_openaq_live_aq(
            self.cfg,
            station_ids=["site_5102"],
            limit=2,
            session=session,
            now_ist=self.now_ist,
        )
        self.assertEqual(first.records_deduplicated, 1)
        self.assertEqual(first.records_accepted, 3)
        self.assertEqual(first.records_inserted, 3)
        self.assertEqual(first.records_updated, 0)

        second = ingest_openaq_live_aq(
            self.cfg,
            station_ids=["site_5102"],
            limit=2,
            session=session,
            now_ist=self.now_ist + timedelta(minutes=5),
        )
        self.assertEqual(second.records_inserted, 0)
        self.assertEqual(second.records_updated, 3)

    def test_retry_rate_limit_and_401_fail_fast(self) -> None:
        fresh_utc = (self.now_ist - timedelta(hours=1)).astimezone(UTC)
        sleeps: list[float] = []

        def handler(url, _headers, _params, _timeout, call_idx):
            if "/12236426/" in url:
                if call_idx == 1:
                    return _MockResponse(429, headers={"Retry-After": "1"}, text="rate limit")
                if call_idx == 2:
                    return _MockResponse(503, text="upstream error")
                return _MockResponse(
                    200, {"results": [_openaq_row(fresh_utc, 25.0, "pm25", "µg/m³")]}
                )
            return _MockResponse(401, text="invalid api key")

        session = _MockSession(handler)
        res = ingest_openaq_live_aq(
            self.cfg,
            station_ids=["site_5102"],
            session=session,
            max_retries=3,
            retry_backoff_sec=0.5,
            sleep_fn=sleeps.append,
            now_ist=self.now_ist,
        )
        self.assertEqual(sleeps, [1.0, 1.0])
        self.assertEqual(res.response_status, "partial_success")
        self.assertEqual(res.records_accepted, 1)
        self.assertIn("HTTP 401", res.error_message or "")

    def test_routing_policy_and_missing_168h_safeguards_preserved(self) -> None:
        routes = self.cfg.routing_policy["routes"]
        self.assertEqual(len(routes), 6)
        for route in routes:
            self.assertEqual(route["missing_reference_fallback"], "abs_hgbr")
            self.assertEqual(route["missing_weather_fallback"], "rolling_mean_168h")
        self.assertEqual(self.cfg.freshness_thresholds["aq_stale_after_hours"], 3)
        self.assertEqual(self.cfg.freshness_thresholds["aq_offline_after_hours"], 24)
        self.assertEqual(self.cfg.freshness_thresholds["min_station_history_hours"], 24)

    def test_http_500_exhausts_retries_and_preserves_failure_run(self) -> None:
        sleeps: list[float] = []
        session = _MockSession(
            lambda *_args: _MockResponse(500, text="internal server error")
        )
        res = ingest_openaq_live_aq(
            self.cfg,
            station_ids=["site_5102"],
            session=session,
            max_retries=2,
            retry_backoff_sec=0.25,
            sleep_fn=sleeps.append,
            now_ist=self.now_ist,
        )
        self.assertEqual(res.response_status, "failed")
        self.assertFalse(res.station_coverage_complete)
        self.assertEqual(res.records_accepted, 0)
        # 2 sensors x 3 attempts = 6 calls, 2 backoff sleeps per sensor = 4 sleeps
        self.assertEqual(len(session.calls), 6)
        self.assertEqual(sleeps, [0.25, 0.5, 0.25, 0.5])
        self.assertIn("HTTP 500", res.error_message or "")

        conn = duckdb.connect(str(self.cfg.storage["live_aq_db"]))
        try:
            run_row = conn.execute(
                "SELECT response_status, error_message FROM aq_ingestion_runs WHERE run_id = ?;",
                [res.run_id],
            ).fetchone()
            self.assertEqual(run_row[0], "failed")
            self.assertIn("HTTP 500", run_row[1])
            fresh_statuses = [
                r[0]
                for r in conn.execute(
                    "SELECT freshness_status FROM aq_sensor_freshness WHERE station_id = 'site_5102';"
                ).fetchall()
            ]
            self.assertEqual(fresh_statuses, ["error", "error"])
        finally:
            conn.close()

    def test_empty_measurement_response_marks_offline_not_success(self) -> None:
        session = _MockSession(lambda *_args: _MockResponse(200, {"results": []}))
        res = ingest_openaq_live_aq(
            self.cfg,
            station_ids=["site_5102"],
            session=session,
            now_ist=self.now_ist,
        )
        self.assertEqual(res.response_status, "empty")
        self.assertFalse(res.station_coverage_complete)
        self.assertEqual(res.records_accepted, 0)
        self.assertEqual(
            [s.freshness_status for s in res.sensor_summaries],
            ["offline", "offline"],
        )


if __name__ == "__main__":
    unittest.main()
