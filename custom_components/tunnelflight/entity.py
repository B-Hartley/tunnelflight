"""Shared identity and value helpers for IBA account entities."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime
from typing import Any

from homeassistant.const import CONF_NAME, CONF_USERNAME
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DEFAULT_NAME, DOMAIN
from .coordinator import TunnelflightCoordinator


class TunnelflightEntity(CoordinatorEntity[TunnelflightCoordinator]):
    """Provide one stable identity and account device for every entity."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: TunnelflightCoordinator, key: str) -> None:
        """Preserve released unique IDs, including the original username spelling."""
        super().__init__(coordinator)
        entry = coordinator.config_entry
        suffix = f"_{key}" if key else ""
        self._attr_unique_id = f"{DOMAIN}_{entry.data[CONF_USERNAME]}{suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=(
                entry.options.get(CONF_NAME)
                or entry.data.get(CONF_NAME)
                or entry.title
                or DEFAULT_NAME
            ),
            manufacturer="International Bodyflight Association",
            model="Tunnelflight Account",
        )


def account_date(value: Any) -> date | None:
    """Use HA's local date for timestamps and preserve explicit calendar dates."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, datetime):
            aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
            return dt_util.as_local(aware).date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            if parsed_date := dt_util.parse_date(value):
                return parsed_date
            if parsed_datetime := dt_util.parse_datetime(value):
                return account_date(parsed_datetime)
        timestamp = float(value)
        if not math.isfinite(timestamp):
            return None
        return dt_util.as_local(datetime.fromtimestamp(timestamp, UTC)).date()
    except TypeError, ValueError, OverflowError, OSError:
        return None


def flight_minutes(data: dict[str, Any]) -> int | None:
    """Read the API's normalized duration without inventing a missing zero."""
    total = data.get("total_flight_time_total_minutes")
    return total if type(total) is int and total >= 0 else None


def _status(value: Any) -> bool | None:
    """Distinguish known active/inactive values from an unknown status."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value) if value in (0, 1) else None
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower().replace(" ", "_")
    if normalized in {"1", "yes", "true", "active", "current"}:
        return True
    if normalized in {
        "0",
        "no",
        "false",
        "inactive",
        "not_current",
        "expired",
        "suspended",
    }:
        return False
    return None


def status_value(data: dict[str, Any], key: str) -> bool | None:
    """Read membership or currency status from validated account fields."""
    if (value := _status(data.get(key))) is not None:
        return value
    if key == "currency_flyer":
        return _status(data.get("flyer_currency_status"))
    if key != "payment_status":
        return None
    payment = data.get("paymentData")
    if isinstance(payment, dict):
        return _status(payment.get("paymentStatus"))
    return None


def status_attributes(data: dict[str, Any], key: str) -> dict[str, Any]:
    """Share the expiry-date behavior with binary and legacy status entities."""
    if key == "currency_flyer":
        expiry = account_date(data.get("currency_renewal_date"))
        if expiry is None:
            expiry = account_date(data.get("currency_renewal_date_flyer"))
    else:
        expiry = account_date(data.get("payment_expiry_date"))
        payment = data.get("paymentData")
        if expiry is None and isinstance(payment, dict):
            expiry = account_date(payment.get("nextDate"))
    if expiry is None:
        return {}
    return {
        "expiry_date": expiry.isoformat(),
        "days_remaining": (expiry - dt_util.now().date()).days,
    }
