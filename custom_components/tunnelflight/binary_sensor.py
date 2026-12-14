"""Payment and flying-currency status on the binary sensor platform."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import TunnelflightConfigEntry, TunnelflightCoordinator
from .entity import TunnelflightEntity, status_attributes, status_value

PARALLEL_UPDATES = 0

DESCRIPTIONS = (
    BinarySensorEntityDescription(
        key="payment_status",
        name="Payment status",
        translation_key="payment_status",
        icon="mdi:credit-card",
    ),
    BinarySensorEntityDescription(
        key="currency_flyer",
        name="Flyer currency",
        translation_key="currency_flyer",
        icon="mdi:parachute-outline",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TunnelflightConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create status entities using the entry's existing coordinator."""
    async_add_entities(
        TunnelflightBinarySensor(entry.runtime_data, description)
        for description in DESCRIPTIONS
    )


class TunnelflightBinarySensor(TunnelflightEntity, BinarySensorEntity):
    """Represent a known active/inactive status, or an unknown value."""

    def __init__(
        self,
        coordinator: TunnelflightCoordinator,
        description: BinarySensorEntityDescription,
    ) -> None:
        """Set up the account identity and status description."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        """Return None when the provider did not supply a recognized status."""
        return status_value(self.coordinator.data or {}, self.entity_description.key)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the expiry date without disclosing unrelated account data."""
        return status_attributes(
            self.coordinator.data or {}, self.entity_description.key
        )
