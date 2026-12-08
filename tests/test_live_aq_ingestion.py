import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import requests

from src.config import AppConfig, load_app_config
from src.contracts import IST
from src.ingestion.live_aq_ingest import SCHEMA_VERSION, ingest_live_aq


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


class LiveAQIngestionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = Path(tempfile.mkdtemp(prefix="err_live_aq_test_"))
        self._config_dir = self._tmpdir / "config"
        shutil.copytree(Path("config"), self._config_dir)

        settings_path = self._config_dir / "settings.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["storage"]["live_aq_db"] = str(self._tmpdir / "live" / "aq.duckdb")
        settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

        self.cfg: AppConfig = load_app_config(
            config_dir=self._config_dir,
            env={"ERR_ENV": "development", "XKDR_API_KEY": "test-key-not-real"},
            use_dotenv=False,
            require_secrets=True,
        )
        self.now_ist = datetime(2026, 12, 8, 16, 10, tzinfo=IST)

    def tearDown(self) -> None:
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def test_successful_retrieval_null_preservation_and_schema_version(self) -> None:
        rows = [
            {
                "station_id": "site_5106",
                "parameter_name": "PM2.5",
                "period_start": "2026-12-08T15:00:00",
                "mean": 42.5,
                "count": 4,
            },
            {
                "station_id": "site_5399",
                "parameter_name": "PM2.5",
                "period_start": "2026-12-08T15:00:00",
                "mean": None,
                "count": 0,
            },
            {
                "station_id": "site_5102",
                "parameter_name": "PM10",
                "period_start": "2026-12-08T15:00:00+05:30",
                "mean": 88.0,
                "unit": "ug/m3",
                "count": 4,
            },
        ]
        session = _MockSession(
            lambda *_: _MockResponse(200, {"data": rows}, headers={"X-Truncated": "false"})
        )
        res = ingest_live_aq(
            self.cfg,
            start_date=date(2026, 12, 7),
            end_date=date(2026, 12, 8),
            session=session,
            now_ist=self.now_ist,
        )
        self.assertEqual(res.http_status, 200)
        self.assertEqual(res.response_status, "success")
        self.assertTrue(res.station_coverage_complete)
        self.assertEqual(res.records_received, 3)
        self.assertEqual(res.records_accepted, 3)
        self.assertEqual(res.records_rejected, 0)
        self.assertEqual(res.records_inserted, 3)
        self.assertEqual(res.records_updated, 0)

        conn = duckdb.connect(str(self.cfg.storage["live_aq_db"]))
        try:
            ver = conn.execute(
                "SELECT schema_version FROM schema_metadata WHERE component = 'live_aq_ingestion';"
            ).fetchone()[0]
            self.assertEqual(ver, SCHEMA_VERSION)

            null_val = conn.execute(
                "SELECT value, raw_value FROM aq_observations WHERE station_id = 'site_5399';"
            ).fetchone()
            self.assertIsNone(null_val[0])
            self.assertIsNone(null_val[1])
        finally:
            conn.close()

    def test_empty_response(self) -> None:
        session = _MockSession(lambda *_: _MockResponse(200, {"data": []}))
        res = ingest_live_aq(self.cfg, session=session, now_ist=self.now_ist)
        self.assertEqual(res.response_status, "empty")
        self.assertFalse(res.station_coverage_complete)
        self.assertEqual(res.records_received, 0)
        self.assertEqual(res.missing_stations, ("site_5102", "site_5106", "site_5399"))

    def test_partial_station_coverage(self) -> None:
        rows = [
            {
                "station_id": "site_5399",
                "parameter_name": "PM2.5",
                "period_start": "2026-12-08T15:00:00",
                "mean": 31.2,
            }
        ]
        session = _MockSession(lambda *_: _MockResponse(200, {"data": rows}))
        res = ingest_live_aq(self.cfg, session=session, now_ist=self.now_ist)
        self.assertEqual(res.response_status, "partial_success")
        self.assertFalse(res.station_coverage_complete)
        self.assertEqual(res.stations_observed, ("site_5399",))
        self.assertEqual(res.missing_stations, ("site_5102", "site_5106"))

    def test_duplicate_records_and_idempotent_repeated_ingestion(self) -> None:
        rows = [
            {
                "station_id": "site_5106",
                "parameter_name": "PM2.5",
                "period_start": "2026-12-08T15:00:00",
                "mean": 40.0,
            },
            {
                "station_id": "site_5106",
                "parameter_name": "PM2.5",
                "period_start": "2026-12-08T15:00:00",
                "mean": 41.0,
            },
            {
                "station_id": "site_5399",
                "parameter_name": "PM2.5",
                "period_start": "2026-12-08T15:00:00",
                "mean": 25.0,
            },
            {
                "station_id": "site_5102",
                "parameter_name": "PM10",
                "period_start": "2026-12-08T15:00:00",
                "mean": 70.0,
            },
        ]
        session = _MockSession(lambda *_: _MockResponse(200, {"data": rows}))
        first = ingest_live_aq(self.cfg, session=session, now_ist=self.now_ist)
        self.assertEqual(first.records_received, 4)
        self.assertEqual(first.records_accepted, 3)
        self.assertEqual(first.records_deduplicated, 1)
        self.assertEqual(first.records_inserted, 3)
        self.assertEqual(first.records_updated, 0)

        second = ingest_live_aq(
            self.cfg,
            session=session,
            now_ist=self.now_ist + timedelta(minutes=5),
        )
        self.assertEqual(second.records_inserted, 0)
        self.assertEqual(second.records_updated, 3)

        conn = duckdb.connect(str(self.cfg.storage["live_aq_db"]))
        try:
            count = conn.execute("SELECT COUNT(*) FROM aq_observations;").fetchone()[0]
            self.assertEqual(count, 3)
        finally:
            conn.close()

    def test_invalid_records_rejected_and_traced(self) -> None:
        rows = [
            {
                "station_id": "site_9999",
                "parameter_name": "PM2.5",
                "period_start": "2026-12-08T15:00:00",
                "mean": 10.0,
            },
            {
                "station_id": "site_5106",
                "parameter_name": "PM2.5",
                "period_start": "not-a-timestamp",
                "mean": 10.0,
            },
            {
                "station_id": "site_5106",
                "parameter_name": "PM2.5",
                "period_start": "2026-12-08T15:00:00",
                "mean": "bad_number",
            },
            {
                "station_id": "site_5106",
                "parameter_name": "PM2.5",
                "period_start": "2026-12-08T15:00:00",
                "mean": 10.0,
                "unit": "ppb",
            },
            {
                "station_id": "site_5106",
                "parameter_name": "O3",
                "period_start": "2026-12-08T15:00:00",
                "mean": 10.0,
            },
        ]
        session = _MockSession(lambda *_: _MockResponse(200, {"data": rows}))
        res = ingest_live_aq(self.cfg, session=session, now_ist=self.now_ist)
        self.assertEqual(res.records_received, 5)
        self.assertEqual(res.records_accepted, 0)
        self.assertEqual(res.records_rejected, 5)
        self.assertEqual(res.response_status, "partial_success")

        conn = duckdb.connect(str(self.cfg.storage["live_aq_db"]))
        try:
            reasons = [
                r[0]
                for r in conn.execute(
                    "SELECT rejection_reason FROM aq_ingestion_rejections WHERE run_id = ?;",
                    [res.run_id],
                ).fetchall()
            ]
            self.assertEqual(len(reasons), 5)
            self.assertTrue(any(r.startswith("unknown_station") for r in reasons))
            self.assertTrue(any(r.startswith("invalid_timestamp") for r in reasons))
            self.assertTrue(any(r.startswith("invalid_value") for r in reasons))
            self.assertTrue(any("unit" in r for r in reasons))
            self.assertTrue(any("parameter" in r for r in reasons))
        finally:
            conn.close()

    def test_truncation_triggers_split_and_records_unsplit_leaf(self) -> None:
        def handler(_url, _headers, params, _timeout, _call_idx):
            stations = [v for k, v in params if k == "station"]
            if len(stations) > 1:
                return _MockResponse(200, {"data": []}, headers={"X-Truncated": "true"})
            st = stations[0]
            # Keep site_5106 truncated even on single-day leaf to verify truncated flag propagation
            is_trunc = "true" if st == "site_5106" else "false"
            return _MockResponse(
                200,
                {
                    "data": [
                        {
                            "station_id": st,
                            "parameter_name": "PM2.5",
                            "period_start": "2026-12-08T15:00:00",
                            "mean": 33.0,
                        }
                    ]
                },
                headers={"X-Truncated": is_trunc},
            )

        session = _MockSession(handler)
        res = ingest_live_aq(
            self.cfg,
            start_date=date(2026, 12, 8),
            end_date=date(2026, 12, 8),
            session=session,
            now_ist=self.now_ist,
        )
        self.assertTrue(res.truncated)
        self.assertEqual(res.records_accepted, 3)
        self.assertEqual(res.response_status, "partial_success")

    def test_http_401_fails_without_retry(self) -> None:
        sleeps: list[float] = []
        session = _MockSession(
            lambda *_: _MockResponse(401, {"error": "unauthorized"}, text="unauthorized")
        )
        res = ingest_live_aq(
            self.cfg,
            session=session,
            max_retries=3,
            sleep_fn=sleeps.append,
            now_ist=self.now_ist,
        )
        self.assertEqual(res.response_status, "failed")
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(sleeps, [])
        self.assertIn("HTTP 401", res.error_message or "")

    def test_retry_on_429_and_503_recovers(self) -> None:
        sleeps: list[float] = []

        def handler(_url, _headers, _params, _timeout, call_idx):
            if call_idx == 1:
                return _MockResponse(429, headers={"Retry-After": "2"}, text="rate limited")
            if call_idx == 2:
                return _MockResponse(503, text="unavailable")
            return _MockResponse(
                200,
                {
                    "data": [
                        {
                            "station_id": "site_5399",
                            "parameter_name": "PM2.5",
                            "period_start": "2026-12-08T15:00:00",
                            "mean": 28.0,
                        }
                    ]
                },
            )

        session = _MockSession(handler)
        res = ingest_live_aq(
            self.cfg,
            station_ids=["site_5399"],
            session=session,
            max_retries=3,
            retry_backoff_sec=0.5,
            sleep_fn=sleeps.append,
            now_ist=self.now_ist,
        )
        self.assertEqual(res.response_status, "success")
        self.assertEqual(len(session.calls), 3)
        self.assertEqual(sleeps, [2.0, 1.0])

    def test_connection_exception_exhausts_retries_and_logs_run(self) -> None:
        sleeps: list[float] = []

        def handler(*_args):
            raise requests.exceptions.Timeout("timed out")

        session = _MockSession(handler)
        res = ingest_live_aq(
            self.cfg,
            session=session,
            max_retries=2,
            retry_backoff_sec=0.5,
            sleep_fn=sleeps.append,
            now_ist=self.now_ist,
        )
        self.assertEqual(res.response_status, "failed")
        self.assertEqual(len(session.calls), 3)
        self.assertEqual(sleeps, [0.5, 1.0])
        self.assertIn("timed out", res.error_message or "")

        conn = duckdb.connect(str(self.cfg.storage["live_aq_db"]))
        try:
            row = conn.execute(
                "SELECT response_status, error_message FROM aq_ingestion_runs WHERE run_id = ?;",
                [res.run_id],
            ).fetchone()
            self.assertEqual(row[0], "failed")
            self.assertIn("timed out", row[1])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
