"""Verify the public diagnostics download exposes only local health metadata."""

import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from custom_components.tunnelflight.api import CannotConnect
from custom_components.tunnelflight.const import DOMAIN
from custom_components.tunnelflight.coordinator import TunnelflightCoordinator
from custom_components.tunnelflight.diagnostics import (
    async_get_config_entry_diagnostics,
)
from tests.common import MockConfigEntry

CANARIES = {
    "username": "diagnostics-username-canary",
    "password": "diagnostics-password-canary",
    "member_id": "86753097531",
    "title": "diagnostics-title-canary",
    "unique_id": "diagnostics-unique-id-canary",
    "options": "diagnostics-options-canary",
    "email": "diagnostics-email-canary@example.invalid",
    "name": "diagnostics-person-name-canary",
    "token": "diagnostics-token-canary",
    "cookie": "diagnostics-cookie-canary",
    "date": "2099-02-03T04:05:06Z",
    "category": "diagnostics-category-canary",
    "skill": "diagnostics-skill-canary",
    "instructor": "diagnostics-instructor-canary",
    "comment": "diagnostics-flight-comment-canary",
    "exception": "diagnostics-exception-canary",
    "future_field": "diagnostics-future-field-canary",
}


@pytest.fixture
def private_entry(hass, api_mock):
    """Seed every potential source with private synthetic canaries."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        title=CANARIES["title"],
        unique_id=CANARIES["unique_id"],
        data={key: CANARIES[key] for key in ("username", "password", "member_id")},
        options={"future_option": {"sensitive": CANARIES["options"]}},
    )
    entry.add_to_hass(hass)
    api_mock.member_id = CANARIES["member_id"]
    api_mock._username = CANARIES["username"]
    api_mock._password = CANARIES["password"]
    api_mock._token = CANARIES["token"]
    api_mock._session.cookie_jar = {"session": CANARIES["cookie"]}
    api_mock.get_user_data.return_value.update(
        {
            "member_id": CANARIES["member_id"],
            "screen_name": CANARIES["username"],
            "email": CANARIES["email"],
            "real_name": CANARIES["name"],
            "last_flight": CANARIES["date"],
            "skills_by_category": {
                CANARIES["category"]: [
                    {
                        "name": CANARIES["skill"],
                        "status": "open",
                        "instructor": CANARIES["instructor"],
                        "approval_date": CANARIES["date"],
                    }
                ],
            },
            "logbook_entries": [{"comment": CANARIES["comment"]}],
            "unexpected_future_api_field": {"nested": [CANARIES["future_field"]]},
        }
    )
    return entry


@pytest.mark.parametrize("lifecycle", ["loaded", "failed_refresh", "unloaded"])
async def test_public_download_has_fixed_allowlist_and_no_private_canaries(
    hass, hass_client, private_entry, api_mock, lifecycle
):
    """Inspect the complete HA HTTP envelope, not just the integration's return value."""
    with patch("custom_components.tunnelflight.TunnelflightApi", return_value=api_mock):
        assert await hass.config_entries.async_setup(private_entry.entry_id)
        await hass.async_block_till_done()
    coordinator = private_entry.runtime_data
    if lifecycle == "failed_refresh":
        coordinator.async_set_update_error(CannotConnect(CANARIES["exception"]))
    elif lifecycle == "unloaded":
        assert await hass.config_entries.async_unload(private_entry.entry_id)
    await hass.async_block_till_done()
    provider_calls_before = list(api_mock.mock_calls)

    assert await async_setup_component(hass, "diagnostics", {})
    await hass.async_block_till_done()
    client = await hass_client()
    response = await client.get(
        f"/api/diagnostics/config_entry/{private_entry.entry_id}"
    )
    assert response.status == 200
    download = await response.json()

    loaded = lifecycle != "unloaded"
    assert download["data"] == {
        "config_entry": {
            "version": 2,
            "minor_version": 1,
            "state": "loaded" if loaded else "not_loaded",
            "disabled": False,
            "polling_disabled_by_user": False,
        },
        "runtime": {
            "coordinator_available": loaded,
            "snapshot_available": loaded,
            "last_update_success": lifecycle == "loaded" if loaded else None,
            "snapshot_unavailable_sections": [],
            "poll_interval_seconds": 21600.0,
        },
        "entities": {"registered": 9, "disabled": 1},
    }
    assert download["integration_manifest"]["domain"] == DOMAIN
    assert isinstance(download["integration_manifest"]["version"], str)
    assert isinstance(download["home_assistant"]["version"], str)
    # HA appends repair issues separately. This integration registers none.
    assert download["issues"] == []
    serialized = json.dumps(download)
    for canary in (*CANARIES.values(), "2099-02-03", private_entry.entry_id):
        assert canary not in serialized
    assert api_mock.mock_calls == provider_calls_before


@pytest.mark.parametrize("runtime", ["missing", "none", "unexpected"])
@pytest.mark.parametrize(
    "state",
    [
        ConfigEntryState.NOT_LOADED,
        ConfigEntryState.SETUP_ERROR,
        ConfigEntryState.SETUP_RETRY,
    ],
)
async def test_diagnostics_without_a_loaded_coordinator(hass, runtime, state):
    """Disabled and failed entries remain diagnosable without runtime data."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        minor_version=3,
        state=state,
        reason=CANARIES["exception"],
        disabled_by=ConfigEntryDisabler.USER,
        pref_disable_polling=True,
        data={"username": CANARIES["username"], "password": CANARIES["password"]},
    )
    entry.add_to_hass(hass)
    if runtime != "missing":
        entry.runtime_data = (
            None if runtime == "none" else {"private": CANARIES["future_field"]}
        )

    assert await async_get_config_entry_diagnostics(hass, entry) == {
        "config_entry": {
            "version": 2,
            "minor_version": 3,
            "state": state.value,
            "disabled": True,
            "polling_disabled_by_user": True,
        },
        "runtime": {
            "coordinator_available": False,
            "snapshot_available": False,
            "last_update_success": None,
            "snapshot_unavailable_sections": [],
            "poll_interval_seconds": 21600.0,
        },
        "entities": {"registered": 0, "disabled": 0},
    }


@pytest.mark.parametrize("interval", [None, timedelta(minutes=30)])
async def test_runtime_reports_current_interval_and_absent_snapshot(
    hass, config_entry, api_mock, interval
):
    """Read health from the coordinator without attempting its first refresh."""
    config_entry.add_to_hass(hass)
    coordinator = TunnelflightCoordinator(hass, config_entry, api_mock)
    coordinator.update_interval = interval
    coordinator.async_set_update_error(CannotConnect(CANARIES["exception"]))
    config_entry.runtime_data = coordinator

    data = await async_get_config_entry_diagnostics(hass, config_entry)
    assert data["runtime"] == {
        "coordinator_available": True,
        "snapshot_available": False,
        "last_update_success": False,
        "snapshot_unavailable_sections": [],
        "poll_interval_seconds": 1800.0 if interval else None,
    }
    assert api_mock.mock_calls == []


async def test_entity_counts_are_scoped_to_the_requested_entry(hass, config_entry):
    """Only aggregate counts leave the registry; other accounts are excluded."""
    config_entry.add_to_hass(hass)
    other = MockConfigEntry(domain=DOMAIN, data={"username": CANARIES["username"]})
    other.add_to_hass(hass)
    registry = er.async_get(hass)
    for entry, identifier, disabled in (
        (config_entry, "private-entity-one", None),
        (config_entry, "private-entity-two", er.RegistryEntryDisabler.USER),
        (other, "private-other-account-entity", None),
    ):
        registry.async_get_or_create(
            "sensor",
            DOMAIN,
            identifier,
            config_entry=entry,
            original_name=CANARIES["name"],
            disabled_by=disabled,
        )

    data = await async_get_config_entry_diagnostics(hass, config_entry)
    assert data["entities"] == {"registered": 2, "disabled": 1}
    serialized = json.dumps(data)
    assert "private-" not in serialized
    assert CANARIES["name"] not in serialized


async def test_diagnostics_reports_only_unavailable_section_names(
    hass, config_entry, api_mock, account_data
):
    config_entry.add_to_hass(hass)
    coordinator = TunnelflightCoordinator(hass, config_entry, api_mock)
    coordinator.data = {
        **account_data,
        "skills_levels_available": False,
        "logbook_skills_available": False,
        "private": CANARIES["future_field"],
    }
    config_entry.runtime_data = coordinator
    data = await async_get_config_entry_diagnostics(hass, config_entry)
    assert data["runtime"]["snapshot_unavailable_sections"] == [
        "skills_levels",
        "logbook_skills",
    ]
    assert CANARIES["future_field"] not in json.dumps(data)
