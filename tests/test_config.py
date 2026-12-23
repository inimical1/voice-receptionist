"""Unit tests for configuration loader and schema validation."""
from pathlib import Path

import pytest
from pydantic import ValidationError

from receptionist.config import BusinessConfig, load_business_config


def test_valid_salon_config():
    # Verifies that the production salon.yaml loads completely with all fields typed correctly.
    salon_path = Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml"
    config = load_business_config(salon_path)

    assert isinstance(config, BusinessConfig)
    assert config.business.name == "Samantha Salon"
    assert config.business.type == "salon"
    assert config.business.timezone == "Asia/Kolkata"
    assert config.business.languages == ["en", "hi", "ta"]
    assert config.business.hours["mon-sat"] == "10:00-20:00"
    assert config.business.hours["sun"] == "11:00-18:00"

    assert len(config.services) == 5
    haircut = config.services[0]
    assert haircut.name == "Haircut"
    assert haircut.duration_minutes == 30
    assert haircut.price_inr == 400

    assert len(config.faqs) == 5
    assert "walk-ins" in config.faqs[0].question.lower()
    assert "connect you" in config.handoff_message
    assert "Warm, friendly" in config.tone


def test_invalid_missing_required_fields(tmp_path):
    # Verifies that omitting a required top-level key like services raises a validation error.
    invalid_yaml = tmp_path / "missing_services.yaml"
    invalid_yaml.write_text(
        """
business:
  name: "Sample Salon"
  type: salon
  timezone: Asia/Kolkata
  languages: [en]
  hours:
    mon-fri: "09:00-17:00"
handoff_message: "Hold on"
tone: "Polite"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_business_config(invalid_yaml)


def test_invalid_service_negative_values(tmp_path):
    # Verifies that non-positive duration or negative price triggers validation failure.
    invalid_yaml = tmp_path / "negative_service.yaml"
    invalid_yaml.write_text(
        """
business:
  name: "Sample Salon"
  type: salon
  timezone: Asia/Kolkata
  languages: [en]
  hours:
    mon-fri: "09:00-17:00"
services:
  - name: "Invalid Haircut"
    duration_minutes: -10
    price_inr: -100
handoff_message: "Hold on"
tone: "Polite"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_business_config(invalid_yaml)


def test_invalid_timezone(tmp_path):
    # Verifies that an invalid IANA timezone string is rejected during validation.
    invalid_yaml = tmp_path / "bad_timezone.yaml"
    invalid_yaml.write_text(
        """
business:
  name: "Sample Salon"
  type: salon
  timezone: "Invalid/Fictional_Zone"
  languages: [en]
  hours:
    mon-fri: "09:00-17:00"
services:
  - name: "Haircut"
    duration_minutes: 30
    price_inr: 400
handoff_message: "Hold on"
tone: "Polite"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_business_config(invalid_yaml)


def test_reject_unknown_fields(tmp_path):
    # Verifies that unknown keys at root or nested levels are strictly forbidden.
    root_extra = tmp_path / "root_extra.yaml"
    root_extra.write_text(
        """
business:
  name: "Sample Salon"
  type: salon
  timezone: Asia/Kolkata
  languages: [en]
  hours:
    mon-fri: "09:00-17:00"
services:
  - name: "Haircut"
    duration_minutes: 30
    price_inr: 400
handoff_message: "Hold on"
tone: "Polite"
unknown_root_key: "not allowed"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError) as excinfo:
        load_business_config(root_extra)
    assert "extra_forbidden" in str(excinfo.value)

    nested_extra = tmp_path / "nested_extra.yaml"
    nested_extra.write_text(
        """
business:
  name: "Sample Salon"
  type: salon
  timezone: Asia/Kolkata
  languages: [en]
  hours:
    mon-fri: "09:00-17:00"
  unexpected_business_key: "forbidden"
services:
  - name: "Haircut"
    duration_minutes: 30
    price_inr: 400
handoff_message: "Hold on"
tone: "Polite"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError) as excinfo_nested:
        load_business_config(nested_extra)
    assert "extra_forbidden" in str(excinfo_nested.value)


def test_invalid_business_hours_format_or_day(tmp_path):
    # Verifies that unrecognized day keys or incorrect time formats are rejected.
    bad_day = tmp_path / "bad_day.yaml"
    bad_day.write_text(
        """
business:
  name: "Sample Salon"
  type: salon
  timezone: Asia/Kolkata
  languages: [en]
  hours:
    mon-funday: "09:00-17:00"
services:
  - name: "Haircut"
    duration_minutes: 30
    price_inr: 400
handoff_message: "Hold on"
tone: "Polite"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_business_config(bad_day)

    bad_format = tmp_path / "bad_format.yaml"
    bad_format.write_text(
        """
business:
  name: "Sample Salon"
  type: salon
  timezone: Asia/Kolkata
  languages: [en]
  hours:
    mon-fri: "9am-5pm"
services:
  - name: "Haircut"
    duration_minutes: 30
    price_inr: 400
handoff_message: "Hold on"
tone: "Polite"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_business_config(bad_format)


def test_invalid_business_hours_open_after_close(tmp_path):
    # Verifies that opening time equal to or after closing time is rejected.
    inverted_hours = tmp_path / "inverted_hours.yaml"
    inverted_hours.write_text(
        """
business:
  name: "Sample Salon"
  type: salon
  timezone: Asia/Kolkata
  languages: [en]
  hours:
    mon-fri: "18:00-09:00"
services:
  - name: "Haircut"
    duration_minutes: 30
    price_inr: 400
handoff_message: "Hold on"
tone: "Polite"
""",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_business_config(inverted_hours)
