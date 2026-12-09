from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    IST: timezone | ZoneInfo = ZoneInfo("Asia/Kolkata")
except ZoneInfoNotFoundError:
    IST = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")

ALLOWED_PARAMETERS: frozenset[str] = frozenset({"PM2.5", "PM10"})
ALLOWED_AQ_UNIT = "ug/m3"
ALLOWED_HORIZONS: frozenset[int] = frozenset({24, 48, 72})
ALLOWED_QA_CATEGORIES: frozenset[str] = frozenset(
    {
        "plausible_environmental_event",
        "requires_further_investigation",
        "strongly_suspicious",
        "confirmed_invalid",
        "unscreened",
    }
)
ALLOWED_RELIABILITY_TIERS: frozenset[str] = frozenset(
    {"high", "moderate", "low", "unavailable"}
)
WEATHER_VARIABLE_NAMES: tuple[str, ...] = (
    "temperature_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "wind_direction_10m",
    "precipitation",
    "surface_pressure",
    "cloud_cover",
)


class ContractValidationError(ValueError):
    """Raised when an AQ, weather forecast, or prediction record violates its contract."""


def parse_ist_timestamp(value: datetime | str, assume_ist: bool = False) -> datetime:
    """Parse or convert a timestamp to timezone-aware IST.

    Naive timestamps are rejected unless `assume_ist=True` explicitly states
    the source convention.
    """
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ContractValidationError(f"Invalid ISO timestamp '{value}': {exc}") from exc
    elif isinstance(value, datetime):
        dt = value
    else:
        raise ContractValidationError(f"Unsupported timestamp type: {type(value).__name__}")

    if dt.tzinfo is None or dt.utcoffset() is None:
        if not assume_ist:
            raise ContractValidationError(
                f"Ambiguous naive timestamp '{dt.isoformat()}'; timezone offset or assume_ist=True required."
            )
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def format_ist_timestamp(dt: datetime) -> str:
    return parse_ist_timestamp(dt, assume_ist=False).isoformat()


def _validate_optional_float(value: Any, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ContractValidationError(f"{field_name} cannot be boolean.")
    try:
        f = float(value)
    except (TypeError, ValueError) as exc:
        raise ContractValidationError(f"{field_name} must be numeric or None, got {value!r}") from exc
    if math.isnan(f) or math.isinf(f):
        raise ContractValidationError(f"{field_name} must be finite or None (use None for missing).")
    return f


def _require_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractValidationError(f"{field_name} must be a non-empty string.")
    return value.strip()


@dataclass(frozen=True)
class AQObservationRecord:
    station_id: str
    parameter_name: str
    valid_timestamp_ist: datetime
    value: float | None
    unit: str
    source: str
    ingested_at_ist: datetime
    qa_category: str = "unscreened"
    is_training_target_valid: bool = False
    is_primary_training_eligible: bool = False
    source_location_id: str | None = None
    source_sensor_id: str | None = None
    source_timestamp_raw: str | None = None
    source_owner: str | None = None
    source_provider: str | None = None
    license_status: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "station_id", _require_non_empty_str(self.station_id, "station_id"))
        if self.parameter_name not in ALLOWED_PARAMETERS:
            raise ContractValidationError(f"Unsupported parameter_name: {self.parameter_name}")
        object.__setattr__(
            self,
            "valid_timestamp_ist",
            parse_ist_timestamp(self.valid_timestamp_ist, assume_ist=False),
        )
        object.__setattr__(self, "value", _validate_optional_float(self.value, "value"))
        if self.unit != ALLOWED_AQ_UNIT:
            raise ContractValidationError(f"Expected unit '{ALLOWED_AQ_UNIT}', got '{self.unit}'")
        object.__setattr__(self, "source", _require_non_empty_str(self.source, "source"))
        object.__setattr__(
            self,
            "ingested_at_ist",
            parse_ist_timestamp(self.ingested_at_ist, assume_ist=False),
        )
        if self.qa_category not in ALLOWED_QA_CATEGORIES:
            raise ContractValidationError(f"Invalid qa_category: {self.qa_category}")

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "station_id": self.station_id,
            "parameter_name": self.parameter_name,
            "valid_timestamp_ist": format_ist_timestamp(self.valid_timestamp_ist),
            "value": self.value,
            "unit": self.unit,
            "source": self.source,
            "ingested_at_ist": format_ist_timestamp(self.ingested_at_ist),
            "qa_category": self.qa_category,
            "is_training_target_valid": self.is_training_target_valid,
            "is_primary_training_eligible": self.is_primary_training_eligible,
        }
        for opt_key in (
            "source_location_id",
            "source_sensor_id",
            "source_timestamp_raw",
            "source_owner",
            "source_provider",
            "license_status",
        ):
            val = getattr(self, opt_key)
            if val is not None:
                payload[opt_key] = val
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any], assume_ist: bool = False) -> AQObservationRecord:
        return cls(
            station_id=data["station_id"],
            parameter_name=data["parameter_name"],
            valid_timestamp_ist=parse_ist_timestamp(data["valid_timestamp_ist"], assume_ist=assume_ist),
            value=data.get("value"),
            unit=data["unit"],
            source=data["source"],
            ingested_at_ist=parse_ist_timestamp(data["ingested_at_ist"], assume_ist=assume_ist),
            qa_category=data.get("qa_category", "unscreened"),
            is_training_target_valid=bool(data.get("is_training_target_valid", False)),
            is_primary_training_eligible=bool(data.get("is_primary_training_eligible", False)),
            source_location_id=data.get("source_location_id"),
            source_sensor_id=data.get("source_sensor_id"),
            source_timestamp_raw=data.get("source_timestamp_raw"),
            source_owner=data.get("source_owner"),
            source_provider=data.get("source_provider"),
            license_status=data.get("license_status"),
        )


@dataclass(frozen=True)
class WeatherForecastRecord:
    station_id: str
    grid_id: str
    grid_lat: float
    grid_lon: float
    valid_timestamp_ist: datetime
    forecast_run_id: str
    fetched_at_ist: datetime
    lead_hours_nominal: int
    model: str
    source: str
    temperature_2m: float | None = None
    relative_humidity_2m: float | None = None
    wind_speed_10m: float | None = None
    wind_direction_10m: float | None = None
    precipitation: float | None = None
    surface_pressure: float | None = None
    cloud_cover: float | None = None
    missing_variables: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "station_id", _require_non_empty_str(self.station_id, "station_id"))
        object.__setattr__(self, "grid_id", _require_non_empty_str(self.grid_id, "grid_id"))
        object.__setattr__(self, "forecast_run_id", _require_non_empty_str(self.forecast_run_id, "forecast_run_id"))
        object.__setattr__(self, "model", _require_non_empty_str(self.model, "model"))
        object.__setattr__(self, "source", _require_non_empty_str(self.source, "source"))
        object.__setattr__(
            self,
            "valid_timestamp_ist",
            parse_ist_timestamp(self.valid_timestamp_ist, assume_ist=False),
        )
        object.__setattr__(
            self,
            "fetched_at_ist",
            parse_ist_timestamp(self.fetched_at_ist, assume_ist=False),
        )
        if int(self.lead_hours_nominal) not in ALLOWED_HORIZONS:
            raise ContractValidationError(f"Invalid lead_hours_nominal: {self.lead_hours_nominal}")
        object.__setattr__(self, "lead_hours_nominal", int(self.lead_hours_nominal))

        actual_missing: list[str] = []
        for var in WEATHER_VARIABLE_NAMES:
            val = _validate_optional_float(getattr(self, var), var)
            object.__setattr__(self, var, val)
            if val is None:
                actual_missing.append(var)
        expected_missing = tuple(actual_missing)
        if self.missing_variables and tuple(self.missing_variables) != expected_missing:
            raise ContractValidationError(
                f"missing_variables mismatch: {tuple(self.missing_variables)} != {expected_missing}"
            )
        object.__setattr__(self, "missing_variables", expected_missing)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "station_id": self.station_id,
            "grid_id": self.grid_id,
            "grid_lat": self.grid_lat,
            "grid_lon": self.grid_lon,
            "valid_timestamp_ist": format_ist_timestamp(self.valid_timestamp_ist),
            "forecast_run_id": self.forecast_run_id,
            "fetched_at_ist": format_ist_timestamp(self.fetched_at_ist),
            "lead_hours_nominal": self.lead_hours_nominal,
            "model": self.model,
            "source": self.source,
            "missing_variables": list(self.missing_variables),
        }
        for var in WEATHER_VARIABLE_NAMES:
            out[var] = getattr(self, var)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any], assume_ist: bool = False) -> WeatherForecastRecord:
        return cls(
            station_id=data["station_id"],
            grid_id=data["grid_id"],
            grid_lat=float(data["grid_lat"]),
            grid_lon=float(data["grid_lon"]),
            valid_timestamp_ist=parse_ist_timestamp(data["valid_timestamp_ist"], assume_ist=assume_ist),
            forecast_run_id=data["forecast_run_id"],
            fetched_at_ist=parse_ist_timestamp(data["fetched_at_ist"], assume_ist=assume_ist),
            lead_hours_nominal=int(data["lead_hours_nominal"]),
            model=data["model"],
            source=data["source"],
            temperature_2m=data.get("temperature_2m"),
            relative_humidity_2m=data.get("relative_humidity_2m"),
            wind_speed_10m=data.get("wind_speed_10m"),
            wind_direction_10m=data.get("wind_direction_10m"),
            precipitation=data.get("precipitation"),
            surface_pressure=data.get("surface_pressure"),
            cloud_cover=data.get("cloud_cover"),
            missing_variables=tuple(data.get("missing_variables", ())),
        )


@dataclass(frozen=True)
class PredictionRecord:
    station_id: str
    parameter_name: str
    horizon_hours: int
    valid_timestamp_ist: datetime
    prediction_value: float | None
    unit: str
    model_id: str
    model_version: str
    source_weather_run_id: str
    aq_roll_mean_168h_available: bool
    fallback_used: str | None
    generated_at_ist: datetime
    reliability_tier: str
    reliability_reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "station_id", _require_non_empty_str(self.station_id, "station_id"))
        if self.parameter_name not in ALLOWED_PARAMETERS:
            raise ContractValidationError(f"Unsupported parameter_name: {self.parameter_name}")
        if int(self.horizon_hours) not in ALLOWED_HORIZONS:
            raise ContractValidationError(f"Invalid horizon_hours: {self.horizon_hours}")
        object.__setattr__(self, "horizon_hours", int(self.horizon_hours))
        object.__setattr__(
            self,
            "valid_timestamp_ist",
            parse_ist_timestamp(self.valid_timestamp_ist, assume_ist=False),
        )
        object.__setattr__(
            self, "prediction_value", _validate_optional_float(self.prediction_value, "prediction_value")
        )
        if self.unit != ALLOWED_AQ_UNIT:
            raise ContractValidationError(f"Expected unit '{ALLOWED_AQ_UNIT}', got '{self.unit}'")
        object.__setattr__(self, "model_id", _require_non_empty_str(self.model_id, "model_id"))
        object.__setattr__(self, "model_version", _require_non_empty_str(self.model_version, "model_version"))
        object.__setattr__(
            self,
            "source_weather_run_id",
            _require_non_empty_str(self.source_weather_run_id, "source_weather_run_id"),
        )
        object.__setattr__(
            self,
            "generated_at_ist",
            parse_ist_timestamp(self.generated_at_ist, assume_ist=False),
        )
        if self.reliability_tier not in ALLOWED_RELIABILITY_TIERS:
            raise ContractValidationError(f"Invalid reliability_tier: {self.reliability_tier}")
        object.__setattr__(self, "reliability_reasons", tuple(self.reliability_reasons))

    def to_dict(self) -> dict[str, Any]:
        return {
            "station_id": self.station_id,
            "parameter_name": self.parameter_name,
            "horizon_hours": self.horizon_hours,
            "valid_timestamp_ist": format_ist_timestamp(self.valid_timestamp_ist),
            "prediction_value": self.prediction_value,
            "unit": self.unit,
            "model_id": self.model_id,
            "model_version": self.model_version,
            "source_weather_run_id": self.source_weather_run_id,
            "aq_roll_mean_168h_available": self.aq_roll_mean_168h_available,
            "fallback_used": self.fallback_used,
            "generated_at_ist": format_ist_timestamp(self.generated_at_ist),
            "reliability_tier": self.reliability_tier,
            "reliability_reasons": list(self.reliability_reasons),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], assume_ist: bool = False) -> PredictionRecord:
        return cls(
            station_id=data["station_id"],
            parameter_name=data["parameter_name"],
            horizon_hours=int(data["horizon_hours"]),
            valid_timestamp_ist=parse_ist_timestamp(data["valid_timestamp_ist"], assume_ist=assume_ist),
            prediction_value=data.get("prediction_value"),
            unit=data["unit"],
            model_id=data["model_id"],
            model_version=data["model_version"],
            source_weather_run_id=data["source_weather_run_id"],
            aq_roll_mean_168h_available=bool(data["aq_roll_mean_168h_available"]),
            fallback_used=data.get("fallback_used"),
            generated_at_ist=parse_ist_timestamp(data["generated_at_ist"], assume_ist=assume_ist),
            reliability_tier=data["reliability_tier"],
            reliability_reasons=tuple(data.get("reliability_reasons", ())),
        )
