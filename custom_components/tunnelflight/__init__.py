"""Set up an IBA Tunnelflight account."""

from homeassistant.const import CONF_NAME, CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .account import create_account_session
from .api import TunnelflightApi
from .const import CONF_MEMBER_ID, DOMAIN
from .coordinator import TunnelflightConfigEntry, TunnelflightCoordinator
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions independently of whether an account is available."""
    async_setup_services(hass)
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: TunnelflightConfigEntry
) -> bool:
    """Validate one isolated account before setting up its entities."""
    session = create_account_session(hass)
    setup_complete = False
    try:
        api = TunnelflightApi(
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
            session,
            expected_member_id=entry.data.get(CONF_MEMBER_ID),
        )
        coordinator = TunnelflightCoordinator(hass, entry, api)
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = coordinator

        # Pin legacy accounts to their verified identity without changing their
        # username-based entity unique IDs or user-customized entry title.
        if entry.data.get(CONF_MEMBER_ID) != api.member_id:
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_MEMBER_ID: api.member_id}
            )

        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        setup_complete = True
        return True
    finally:
        if not setup_complete:
            session.detach()


async def async_unload_entry(
    hass: HomeAssistant, entry: TunnelflightConfigEntry
) -> bool:
    """Unload the platforms; HA then runs entry-owned cleanup callbacks."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_migrate_entry(
    hass: HomeAssistant, entry: TunnelflightConfigEntry
) -> bool:
    """Remove redundant presentation data while preserving every identity."""
    if entry.version > 2:
        return False
    if entry.version == 1:
        data = dict(entry.data)
        data.pop(CONF_NAME, None)
        hass.config_entries.async_update_entry(entry, data=data, version=2)
    return True
