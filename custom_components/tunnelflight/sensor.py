"""Account, flight and skill sensors for IBA Tunnelflight."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from functools import partial
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import CONF_USERNAME, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import TunnelflightConfigEntry, TunnelflightCoordinator
from .entity import (
    TunnelflightEntity,
    account_date,
    flight_minutes,
    status_attributes,
    status_value,
)

PARALLEL_UPDATES = 0

type AccountData = dict[str, Any]
type SensorValue = str | int | float | date | None


@dataclass(frozen=True, kw_only=True)
class TunnelflightSensorDescription(SensorEntityDescription):
    """Describe one account value and its intentionally exposed attributes."""

    value_fn: Callable[[AccountData], SensorValue]
    attributes_fn: Callable[[AccountData], dict[str, Any]] = lambda _: {}


def _membership(data: AccountData) -> str | None:
    """Keep the released membership state while treating absent values as unknown."""
    value = data.get("payment_status")
    payment = data.get("paymentData")
    if not isinstance(value, str) and isinstance(payment, dict):
        value = payment.get("paymentStatus")
    if not isinstance(value, str):
        return None
    return value.strip().lower().replace(" ", "_") or None


def _membership_attributes(data: AccountData) -> dict[str, Any]:
    """Preserve the published attributes without exposing arbitrary API fields."""
    attributes = {}
    for source, target in (
        ("role_name", "role_name"),
        ("screen_name", "username"),
        ("email", "email"),
        ("tunnel_name", "tunnel"),
    ):
        if data.get(source) is not None:
            attributes[target] = data[source]
    if data.get("member_id") is not None:
        attributes["member_id"] = str(data["member_id"]).replace(",", "")
    for sources, target in (
        (("real_name", "name", "user_real_name"), "real_name"),
        (("tunnel_country", "country"), "country"),
    ):
        for source in sources:
            if data.get(source):
                attributes[target] = data[source]
                break
    for key in ("join_date", "last_flight"):
        if key in data:
            parsed = account_date(data[key])
            attributes[key] = parsed.isoformat() if parsed is not None else None
    for key in ("currency_flyer", "currency_instructor", "currency_coach"):
        if key not in data or (
            key != "currency_flyer" and data.get("role_name") == "Flyer"
        ):
            continue
        active = status_value(data, key)
        attributes[key] = (
            "unknown" if active is None else "current" if active else "not_current"
        )
    return attributes


def _duration_attributes(data: AccountData) -> dict[str, Any]:
    """Keep useful conversions for dashboards and existing templates."""
    if (minutes := flight_minutes(data)) is None:
        return {}
    return {"total_minutes": minutes, "hours_decimal": round(minutes / 60, 2)}


def _skill_value(discipline: str, data: AccountData) -> int | None:
    """Keep a known zero level distinct from unavailable skill data."""
    value = data.get(f"{discipline}_level")
    return value if type(value) is int and value >= 0 else None


def _skill_attributes(discipline: str, data: AccountData) -> dict[str, Any]:
    """Use one mapping for the three disciplines without inventing pass status."""
    attributes = {}
    for source, target in (
        (f"{discipline}_level_status", "status"),
        (discipline, "raw_value"),
        (f"{discipline}_pending", "pending"),
        ("level1", "level1"),
        ("level1_pending", "level1_pending"),
    ):
        if data.get(source) is not None:
            attributes[target] = data[source]
    if data.get(f"{discipline}_pending") is True:
        attributes["status"] = "pending"
    return attributes


def _legacy_duration(data: AccountData) -> str | None:
    """Retain the released formatted state only for existing installations."""
    if (minutes := flight_minutes(data)) is None:
        return None
    return f"{minutes // 60}:{minutes % 60:02d} hours"


def _legacy_status(key: str, data: AccountData) -> str | None:
    """Keep existing sensor-domain automations working during their transition."""
    if (active := status_value(data, key)) is None:
        return None
    return "on" if active else "off"


DESCRIPTIONS = (
    TunnelflightSensorDescription(
        key="",
        name=None,
        translation_key="tunnelflight",
        value_fn=_membership,
        attributes_fn=_membership_attributes,
    ),
    TunnelflightSensorDescription(
        key="total_flight_time_minutes",
        name="Total flight time",
        translation_key="total_flight_time_minutes",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.TOTAL,
        value_fn=flight_minutes,
        attributes_fn=_duration_attributes,
    ),
    TunnelflightSensorDescription(
        key="last_flight",
        name="Last flight",
        translation_key="last_flight",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda data: account_date(data.get("last_flight")),
    ),
    *(
        TunnelflightSensorDescription(
            key=f"{discipline}_level",
            name=f"{discipline.capitalize()} level",
            translation_key=f"{discipline}_level",
            value_fn=partial(_skill_value, discipline),
            attributes_fn=partial(_skill_attributes, discipline),
        )
        for discipline in ("static", "dynamic", "formation")
    ),
)

LEGACY_DESCRIPTIONS = (
    TunnelflightSensorDescription(
        key="total_flight_time",
        name="Total flight time (legacy)",
        translation_key="total_flight_time",
        entity_registry_enabled_default=False,
        value_fn=_legacy_duration,
        attributes_fn=_duration_attributes,
    ),
    *(
        TunnelflightSensorDescription(
            key=key,
            name=f"{name} (legacy)",
            translation_key=f"{key}_legacy",
            entity_registry_enabled_default=False,
            value_fn=partial(_legacy_status, key),
            attributes_fn=lambda data, status_key=key: status_attributes(
                data, status_key
            ),
        )
        for key, name in (
            ("payment_status", "Payment status"),
            ("currency_flyer", "Flyer currency"),
        )
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TunnelflightConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the account sensors and discover categories on later snapshots."""
    coordinator = entry.runtime_data
    registry = er.async_get(hass)
    descriptions = list(DESCRIPTIONS)
    for description in LEGACY_DESCRIPTIONS:
        unique_id = f"{DOMAIN}_{entry.data[CONF_USERNAME]}_{description.key}"
        if (
            (entity_id := registry.async_get_entity_id("sensor", DOMAIN, unique_id))
            and (registered := registry.async_get(entity_id))
            and registered.config_entry_id == entry.entry_id
        ):
            descriptions.append(description)
    async_add_entities(
        TunnelflightSensor(coordinator, description) for description in descriptions
    )

    known_categories: set[str] = set()

    @callback
    def add_categories() -> None:
        """Register each new category once; its value always uses current data."""
        categories = (coordinator.data or {}).get("skills_by_category")
        if not isinstance(categories, dict):
            return
        new_categories = sorted(
            name
            for name, skills in categories.items()
            if isinstance(name, str)
            and name
            and isinstance(skills, list)
            and name not in known_categories
        )
        known_categories.update(new_categories)
        if new_categories:
            async_add_entities(
                TunnelflightSkillsCategorySensor(coordinator, name)
                for name in new_categories
            )

    add_categories()
    entry.async_on_unload(coordinator.async_add_listener(add_categories))


class TunnelflightSensor(TunnelflightEntity, SensorEntity):
    """Expose a native value described once for every account."""

    entity_description: TunnelflightSensorDescription

    def __init__(
        self,
        coordinator: TunnelflightCoordinator,
        description: TunnelflightSensorDescription,
    ) -> None:
        """Set up the account identity and sensor description."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        """Distinguish an unavailable skills endpoint from an unknown skill value."""
        return super().available and not (
            self.entity_description.key
            in ("static_level", "dynamic_level", "formation_level")
            and (self.coordinator.data or {}).get("skills_levels_available") is False
        )

    @property
    def native_value(self) -> SensorValue:
        """Return correctly typed data for Home Assistant's sensor platform."""
        return self.entity_description.value_fn(self.coordinator.data or {})

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return only the attributes declared for this sensor."""
        return self.entity_description.attributes_fn(self.coordinator.data or {})


class TunnelflightSkillsCategorySensor(TunnelflightEntity, SensorEntity):
    """Track the current snapshot of skills in a lazily discovered category."""

    _attr_translation_key = "skills_category"
    _attr_entity_registry_enabled_default = False

    def __init__(
        self, coordinator: TunnelflightCoordinator, category_name: str
    ) -> None:
        """Preserve the published category ID without capturing stale skill data."""
        super().__init__(
            coordinator, f"skills_{category_name.lower().replace(' ', '_')}"
        )
        self._category_name = category_name
        self._attr_translation_placeholders = {"category": category_name}

    @property
    def _skills(self) -> list[dict[str, Any]] | None:
        """Read the latest list, distinguishing a removed category from an empty one."""
        categories = (self.coordinator.data or {}).get("skills_by_category")
        if not isinstance(categories, dict):
            return None
        skills = categories.get(self._category_name)
        if not isinstance(skills, list) or any(
            not isinstance(skill, dict) for skill in skills
        ):
            return None
        return skills

    @property
    def available(self) -> bool:
        """Report a missing category or failed account refresh as unavailable."""
        return super().available and self._skills is not None

    @property
    def native_value(self) -> str | None:
        """Retain the released completed/total display using the current skills."""
        if (skills := self._skills) is None:
            return None
        completed = sum(skill.get("status") == "open" for skill in skills)
        return f"{completed}/{len(skills)}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Read current skill attributes and safely format optional approval dates."""
        if (skills := self._skills) is None:
            return {}
        formatted = []
        for skill in skills:
            completion_date = account_date(skill.get("approval_date"))
            formatted.append(
                {
                    "name": skill.get("name"),
                    "status": skill.get("status"),
                    "completion_date": completion_date.isoformat()
                    if completion_date is not None
                    else None,
                    "instructor": skill.get("instructor"),
                }
            )
        return {
            "category": self._category_name,
            "skills_count": len(skills),
            "skills": formatted,
        }
