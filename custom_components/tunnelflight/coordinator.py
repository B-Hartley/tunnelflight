"""Coordinate one IBA account's data and authentication failures."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    AuthenticationError,
    TunnelflightApi,
    TunnelflightError,
    unavailable_sections,
)
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)

type TunnelflightConfigEntry = ConfigEntry[TunnelflightCoordinator]


class TunnelflightCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Refresh a single account without treating cached data as a successful poll."""

    config_entry: TunnelflightConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: TunnelflightConfigEntry,
        api: TunnelflightApi,
    ) -> None:
        """Keep the entry's API client and let HA own refresh scheduling."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=DEFAULT_SCAN_INTERVAL,
        )
        self.api = api

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch a validated snapshot, propagating typed failures to Home Assistant."""
        try:
            data = await self.api.get_user_data()
        except AuthenticationError as err:
            raise ConfigEntryAuthFailed(
                "IBA account authentication failed",
                translation_domain=DOMAIN,
                translation_key="action_auth_failed",
            ) from err
        except TunnelflightError as err:
            raise UpdateFailed(
                "Unable to update the IBA account",
                translation_domain=DOMAIN,
                translation_key="update_failed",
            ) from err
        unavailable = unavailable_sections(data)
        if unavailable != unavailable_sections(self.data):
            if unavailable:
                _LOGGER.info(
                    "IBA membership payment required for: %s", ", ".join(unavailable)
                )
            else:
                _LOGGER.info("IBA optional data has recovered")
        return data
