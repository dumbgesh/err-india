from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

DEFAULT_CONFIG_DIR = Path("config")
ALLOWED_APP_ENVS: frozenset[str] = frozenset({"development", "staging", "production", "test"})
ALLOWED_LOG_LEVELS: frozenset[str] = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
PLACEHOLDER_API_KEYS: frozenset[str] = frozenset({"", "your_api_key_here", "changeme"})


class ConfigValidationError(ValueError):
    """Raised when operational configuration or required environment variables are invalid."""


@dataclass(frozen=True)
class StationConfig:
    station_id: str
    name: str
    lat: float
    lon: float
    icon_grid_id: str
    icon_grid_lat: float
    icon_grid_lon: float
    era5_grid_id: str
    era5_grid_lat: float
    era5_grid_lon: float


@dataclass(frozen=True)
class AppConfig:
    app_env: str
    timezone: str
    xkdr_api_key: str | None
    aq_source: dict[str, Any]
    weather_source: dict[str, Any]
    storage: dict[str, Path]
    freshness_thresholds: dict[str, int]
    logging: dict[str, str]
    stations: tuple[StationConfig, ...]
    routing_policy: dict[str, Any]

    def get_station(self, station_id: str) -> StationConfig:
        for st in self.stations:
            if st.station_id == station_id:
                return st
        raise ConfigValidationError(f"Unknown station_id: {station_id}")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigValidationError(f"Missing configuration file: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigValidationError(f"Invalid JSON in {path}: {exc}") from exc


def load_app_config(
    config_dir: Path = DEFAULT_CONFIG_DIR,
    env: Mapping[str, str] | None = None,
    use_dotenv: bool = True,
    require_secrets: bool = True,
) -> AppConfig:
    """Load and validate centralized ERR operational configuration."""
    if use_dotenv and env is None:
        load_dotenv()
    env_map = env if env is not None else os.environ

    settings = _read_json(config_dir / "settings.json")
    stations_raw = _read_json(config_dir / "stations.json")
    routing = _read_json(config_dir / "routing_policy.json")

    app_env = str(env_map.get("ERR_ENV") or settings.get("app_env", "")).strip().lower()
    if app_env not in ALLOWED_APP_ENVS:
        raise ConfigValidationError(
            f"Invalid app_env '{app_env}'; expected one of {sorted(ALLOWED_APP_ENVS)}"
        )

    tz_name = str(settings.get("timezone", "")).strip()
    if tz_name != "Asia/Kolkata":
        raise ConfigValidationError(f"Operational timezone must be 'Asia/Kolkata', got '{tz_name}'")
    try:
        ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        # Windows Python environments without tzdata fall back to fixed UTC+05:30 in src.contracts.IST
        pass

    api_key = env_map.get("XKDR_API_KEY")
    api_key_clean = api_key.strip() if api_key is not None else None
    if require_secrets and (api_key_clean is None or api_key_clean in PLACEHOLDER_API_KEYS):
        raise ConfigValidationError(
            "Missing or placeholder XKDR_API_KEY environment variable."
        )

    log_cfg = dict(settings.get("logging", {}))
    log_level = str(env_map.get("ERR_LOG_LEVEL") or log_cfg.get("level", "")).strip().upper()
    if log_level not in ALLOWED_LOG_LEVELS:
        raise ConfigValidationError(
            f"Invalid log level '{log_level}'; expected one of {sorted(ALLOWED_LOG_LEVELS)}"
        )
    log_cfg["level"] = log_level

    aq_source = dict(settings.get("aq_source", {}))
    weather_source = dict(settings.get("weather_source", {}))
    if not aq_source.get("base_url") or not weather_source.get("base_url"):
        raise ConfigValidationError("aq_source.base_url and weather_source.base_url are required.")
    if weather_source.get("timezone") != "Asia/Kolkata":
        raise ConfigValidationError("weather_source.timezone must be 'Asia/Kolkata'.")
    if len(weather_source.get("variables", [])) != 7:
        raise ConfigValidationError("weather_source.variables must declare all 7 weather variables.")

    storage_raw = settings.get("storage", {})
    required_storage = ("live_aq_db", "live_weather_db", "serving_db", "qa_policy_path")
    storage: dict[str, Path] = {}
    for key in required_storage:
        val = storage_raw.get(key)
        if not val:
            raise ConfigValidationError(f"Missing storage.{key} configuration.")
        storage[key] = Path(val)

    fresh_raw = settings.get("freshness_thresholds", {})
    freshness: dict[str, int] = {}
    for key in (
        "aq_stale_after_hours",
        "aq_offline_after_hours",
        "weather_stale_after_hours",
        "min_station_history_hours",
    ):
        val = fresh_raw.get(key)
        if not isinstance(val, int) or val <= 0:
            raise ConfigValidationError(f"freshness_thresholds.{key} must be a positive integer.")
        freshness[key] = val
    if freshness["aq_stale_after_hours"] >= freshness["aq_offline_after_hours"]:
        raise ConfigValidationError(
            "aq_stale_after_hours must be strictly less than aq_offline_after_hours."
        )

    stations_list = stations_raw.get("stations", [])
    if not stations_list:
        raise ConfigValidationError("stations.json must define at least one station.")
    seen_ids: set[str] = set()
    parsed_stations: list[StationConfig] = []
    for st in stations_list:
        sid = str(st.get("station_id", "")).strip()
        if not sid or sid in seen_ids:
            raise ConfigValidationError(f"Invalid or duplicate station_id: '{sid}'")
        seen_ids.add(sid)
        parsed_stations.append(
            StationConfig(
                station_id=sid,
                name=str(st["name"]),
                lat=float(st["lat"]),
                lon=float(st["lon"]),
                icon_grid_id=str(st["icon_grid_id"]),
                icon_grid_lat=float(st["icon_grid_lat"]),
                icon_grid_lon=float(st["icon_grid_lon"]),
                era5_grid_id=str(st["era5_grid_id"]),
                era5_grid_lat=float(st["era5_grid_lat"]),
                era5_grid_lon=float(st["era5_grid_lon"]),
            )
        )

    routes = routing.get("routes", [])
    expected_pairs = {(h, p) for h in (24, 48, 72) for p in ("PM2.5", "PM10")}
    actual_pairs = {(int(r["horizon_hours"]), str(r["parameter_name"])) for r in routes}
    if actual_pairs != expected_pairs:
        raise ConfigValidationError(
            f"routing_policy.json routes incomplete: missing={expected_pairs - actual_pairs}"
        )

    return AppConfig(
        app_env=app_env,
        timezone=tz_name,
        xkdr_api_key=api_key_clean,
        aq_source=aq_source,
        weather_source=weather_source,
        storage=storage,
        freshness_thresholds=freshness,
        logging=log_cfg,
        stations=tuple(parsed_stations),
        routing_policy=routing,
    )
