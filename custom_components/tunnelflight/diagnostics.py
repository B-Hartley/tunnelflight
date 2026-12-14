"""Expose an allowlist of local health metadata without account data."""

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .api import unavailable_sections
from .const import DEFAULT_SCAN_INTERVAL
from .coordinator import TunnelflightConfigEntry, TunnelflightCoordinator


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TunnelflightConfigEntry
) -> dict[str, Any]:
    """Return local health only; HA adds integration and Core versions to the file.

    Build this response explicitly. Never copy entry data, options, provider
    snapshots, exception messages or API/session attributes into diagnostics.
    """
    coordinator = getattr(entry, "runtime_data", None)
    if not isinstance(coordinator, TunnelflightCoordinator):
        coordinator = None
    interval = (
        coordinator.update_interval
        if coordinator is not None
        else DEFAULT_SCAN_INTERVAL
    )
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)

    return {
        "config_entry": {
            "version": entry.version,
            "minor_version": entry.minor_version,
            "state": entry.state.value,
            "disabled": entry.disabled_by is not None,
            "polling_disabled_by_user": entry.pref_disable_polling,
        },
        "runtime": {
            "coordinator_available": coordinator is not None,
            "snapshot_available": coordinator is not None
            and coordinator.data is not None,
            "last_update_success": coordinator.last_update_success
            if coordinator is not None
            else None,
            "snapshot_unavailable_sections": unavailable_sections(
                coordinator.data if coordinator is not None else None
            ),
            "poll_interval_seconds": interval.total_seconds()
            if interval is not None
            else None,
        },
        "entities": {
            "registered": len(entities),
            "disabled": sum(entity.disabled_by is not None for entity in entities),
        },
    }
