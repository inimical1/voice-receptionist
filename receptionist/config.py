"""Configuration models and loader for business settings."""
import re
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

VALID_DAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
HOURS_PATTERN = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")


def validate_day_key(day_key: str) -> None:
    # Validates that a day key is a known day abbreviation or hyphenated day range.
    parts = day_key.strip().lower().split("-")
    if len(parts) == 1 and parts[0] in VALID_DAYS:
        return
    if len(parts) == 2 and parts[0] in VALID_DAYS and parts[1] in VALID_DAYS:
        return
    raise ValueError(f"Invalid day key '{day_key}'. Expected single day or range (e.g. 'sun', 'mon-sat').")


def validate_hours_range(hours_str: str) -> None:
    # Ensures hours string matches HH:MM-HH:MM and opening time precedes closing time.
    match = HOURS_PATTERN.match(hours_str.strip())
    if not match:
        raise ValueError(f"Invalid hours format '{hours_str}'. Expected HH:MM-HH:MM in 24-hour time.")
    open_h, open_m, close_h, close_m = map(int, match.groups())
    if (open_h, open_m) >= (close_h, close_m):
        raise ValueError(
            f"Opening time ({open_h:02d}:{open_m:02d}) must be before closing time ({close_h:02d}:{close_m:02d})."
        )


class StrictBaseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BusinessInfo(StrictBaseModel):
    name: str
    type: str
    timezone: str
    languages: list[str] = Field(min_length=1)
    hours: dict[str, str] = Field(min_length=1)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        # Ensures the business timezone string is recognized by the IANA database.
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown timezone: {value}") from exc
        return value

    @field_validator("hours")
    @classmethod
    def validate_hours(cls, value: dict[str, str]) -> dict[str, str]:
        # Validates day keys, 24-hour format, and open-before-close ordering for business hours.
        for day_key, hours_str in value.items():
            validate_day_key(day_key)
            validate_hours_range(hours_str)
        return value


class Service(StrictBaseModel):
    name: str
    duration_minutes: int = Field(gt=0)
    price_inr: int = Field(ge=0)


class FAQ(StrictBaseModel):
    question: str
    answer: str


class BusinessConfig(StrictBaseModel):
    business: BusinessInfo
    services: list[Service] = Field(min_length=1)
    faqs: list[FAQ] = Field(default_factory=list)
    handoff_message: str
    tone: str
    business_id: str | None = None


def load_business_config(config_path: str | Path) -> BusinessConfig:
    # Loads and validates a business YAML file into a typed BusinessConfig model.
    path = Path(config_path)
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise ValueError(f"Expected YAML dictionary in {config_path}, got {type(data).__name__}")
    return BusinessConfig.model_validate(data)
