"""Verify coordinator failure handling with Home Assistant's real coordinator."""

import asyncio
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.tunnelflight.api import (
    AuthenticationError,
    CannotConnect,
    InvalidResponse,
)
from custom_components.tunnelflight.coordinator import TunnelflightCoordinator


@pytest.mark.parametrize(
    "error", [CannotConnect("unavailable"), InvalidResponse("invalid")]
)
async def test_refresh_failure_and_recovery(
    hass, config_entry, api_mock, account_data, error
):
    """A failed poll retains its snapshot but reports failure until a real recovery."""
    config_entry.add_to_hass(hass)
    coordinator = TunnelflightCoordinator(hass, config_entry, api_mock)

    await coordinator.async_refresh()
    assert coordinator.data == account_data
    assert coordinator.last_update_success
    assert coordinator.api is api_mock
    assert coordinator.config_entry is config_entry
    assert coordinator.update_interval == timedelta(hours=6)

    api_mock.get_user_data.side_effect = error
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.data == account_data

    api_mock.get_user_data.side_effect = None
    api_mock.get_user_data.return_value = {**account_data, "static_level": 2}
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert coordinator.data["static_level"] == 2


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (CannotConnect("unavailable"), UpdateFailed),
        (InvalidResponse("invalid"), UpdateFailed),
        (AuthenticationError("authentication failed"), ConfigEntryAuthFailed),
    ],
)
async def test_typed_errors_map_to_home_assistant(
    hass, config_entry, api_mock, error, expected
):
    """Translate API failures without swallowing them or exposing server responses."""
    config_entry.add_to_hass(hass)
    api_mock.get_user_data.side_effect = error
    coordinator = TunnelflightCoordinator(hass, config_entry, api_mock)

    with pytest.raises(expected) as result:
        await coordinator._async_update_data()
    assert result.value.__cause__ is error
    assert result.value.translation_domain == "tunnelflight"
    assert result.value.translation_key == (
        "action_auth_failed" if expected is ConfigEntryAuthFailed else "update_failed"
    )
    assert coordinator.data is None


async def test_authentication_failure_requests_reauth(hass, config_entry, api_mock):
    """An expired account becomes unavailable and starts HA's reauth path."""
    config_entry.add_to_hass(hass)
    coordinator = TunnelflightCoordinator(hass, config_entry, api_mock)
    await coordinator.async_refresh()

    api_mock.get_user_data.side_effect = AuthenticationError("authentication failed")
    with patch(
        "homeassistant.config_entries.ConfigEntry.async_start_reauth_if_available"
    ) as reauth:
        await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert isinstance(coordinator.last_exception, ConfigEntryAuthFailed)
    reauth.assert_called_once_with(hass)


async def test_refresh_cancellation_propagates(hass, config_entry, api_mock):
    """Stopping a pending request cancels the task instead of returning cached success."""
    config_entry.add_to_hass(hass)
    coordinator = TunnelflightCoordinator(hass, config_entry, api_mock)
    started = asyncio.Event()
    blocked = asyncio.Event()

    async def pending_request():
        started.set()
        await blocked.wait()

    api_mock.get_user_data.side_effect = pending_request
    task = hass.async_create_task(coordinator.async_refresh())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not coordinator.last_update_success


async def test_optional_section_logs_only_on_change(
    hass, config_entry, api_mock, account_data, caplog
):
    """Log degradation and recovery without recording account data or repeated warnings."""
    config_entry.add_to_hass(hass)
    coordinator = TunnelflightCoordinator(hass, config_entry, api_mock)
    caplog.set_level("INFO", logger="custom_components.tunnelflight.coordinator")
    api_mock.get_user_data.return_value = {
        **account_data,
        "skills_levels_available": False,
    }
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert caplog.text.count("IBA membership payment required for: skills_levels") == 1
    api_mock.get_user_data.return_value = account_data
    await coordinator.async_refresh()
    assert "IBA optional data has recovered" in caplog.text
