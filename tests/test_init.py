"""Exercise setup, account isolation, migration and HA-owned cleanup."""

from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.helpers import entity_registry as er
from yarl import URL

from custom_components.tunnelflight import async_migrate_entry
from custom_components.tunnelflight.account import create_account_session
from custom_components.tunnelflight.api import AuthenticationError, CannotConnect
from custom_components.tunnelflight.const import DOMAIN
from tests.common import MockConfigEntry


async def test_setup_runtime_and_reload(hass, config_entry, api_mock):
    """One client owns each entry and reload releases its old cookie session."""
    config_entry.add_to_hass(hass)
    sessions = []

    def make_session(hass):
        session = create_account_session(hass)
        sessions.append(session)
        return session

    with (
        patch(
            "custom_components.tunnelflight.create_account_session",
            side_effect=make_session,
        ),
        patch(
            "custom_components.tunnelflight.TunnelflightApi", return_value=api_mock
        ) as factory,
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        assert config_entry.state is ConfigEntryState.LOADED
        assert config_entry.runtime_data.api is api_mock
        assert not sessions[0].closed
        factory.assert_called_once_with(
            "alice", "synthetic-password", sessions[0], expected_member_id="123"
        )
        registry = er.async_get(hass)
        assert registry.async_get_entity_id(
            "binary_sensor", DOMAIN, "tunnelflight_alice_payment_status"
        )
        assert registry.async_get_entity_id(
            "sensor", DOMAIN, "tunnelflight_alice_total_flight_time_minutes"
        )
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()
        assert sessions[0].closed
        assert not sessions[1].closed
        assert sessions[0].cookie_jar is not sessions[1].cookie_jar
        assert factory.call_count == 2
        assert await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()
        assert sessions[1].closed
        assert config_entry.state is ConfigEntryState.NOT_LOADED
        for action in (
            "log_flight_time",
            "find_tunnels",
            "list_countries",
            "refresh_data",
        ):
            assert hass.services.has_service(DOMAIN, action)


async def test_session_cookie_isolation(hass):
    """Account cookies are independent while HA retains ownership of its connector."""
    first = create_account_session(hass)
    second = create_account_session(hass)
    try:
        first.cookie_jar.update_cookies({"session": "account-a"})
        second.cookie_jar.update_cookies({"session": "account-b"})
        assert (
            first.cookie_jar.filter_cookies(URL("https://api.tunnelflight.com"))[
                "session"
            ].value
            == "account-a"
        )
        assert (
            second.cookie_jar.filter_cookies(URL("https://api.tunnelflight.com"))[
                "session"
            ].value
            == "account-b"
        )
        connector = first.connector
        first.detach()
        assert not connector.closed
        assert not second.closed
    finally:
        first.detach()
        second.detach()


@pytest.mark.parametrize(
    ("failure", "state"),
    [
        (CannotConnect("unavailable"), ConfigEntryState.SETUP_RETRY),
        (AuthenticationError("invalid"), ConfigEntryState.SETUP_ERROR),
    ],
)
async def test_failed_first_refresh_closes_session(
    hass, config_entry, api_mock, failure, state
):
    """No platforms or live sessions survive a failed first account refresh."""
    config_entry.add_to_hass(hass)
    api_mock.get_user_data.side_effect = failure
    session = create_account_session(hass)
    with (
        patch(
            "custom_components.tunnelflight.create_account_session",
            return_value=session,
        ),
        patch("custom_components.tunnelflight.TunnelflightApi", return_value=api_mock),
        patch.object(hass.config_entries, "async_forward_entry_setups") as forward,
    ):
        assert not await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert config_entry.state is state
    assert session.closed
    forward.assert_not_called()


async def test_failed_platform_setup_closes_session(hass, config_entry, api_mock):
    """Unexpected setup failure also detaches the account session."""
    config_entry.add_to_hass(hass)
    session = create_account_session(hass)
    with (
        patch(
            "custom_components.tunnelflight.create_account_session",
            return_value=session,
        ),
        patch("custom_components.tunnelflight.TunnelflightApi", return_value=api_mock),
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            side_effect=RuntimeError("setup failed"),
        ),
    ):
        assert not await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert session.closed


async def test_failed_unload_keeps_working_session(hass, config_entry, api_mock):
    """An unload rejected by HA does not sever a still-loaded account."""
    config_entry.add_to_hass(hass)
    session = create_account_session(hass)
    with (
        patch(
            "custom_components.tunnelflight.create_account_session",
            return_value=session,
        ),
        patch("custom_components.tunnelflight.TunnelflightApi", return_value=api_mock),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        with patch.object(
            hass.config_entries, "async_unload_platforms", return_value=False
        ):
            assert not await hass.config_entries.async_unload(config_entry.entry_id)
        assert not session.closed
        assert config_entry.state is ConfigEntryState.FAILED_UNLOAD
        hass.bus.async_fire(EVENT_HOMEASSISTANT_CLOSE)
        await hass.async_block_till_done()
        assert session.closed


async def test_migrate_legacy_account_pins_identity(hass, api_mock):
    """A v1 upgrade retains title, username, entry ID and unique ID."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id="tunnelflight_Alice",
        title="My flying account",
        data={"username": "Alice", "password": "secret", "name": "My flying account"},
    )
    entry.add_to_hass(hass)
    entry_id = entry.entry_id
    with patch("custom_components.tunnelflight.TunnelflightApi", return_value=api_mock):
        assert await hass.config_entries.async_setup(entry_id)
        await hass.async_block_till_done()
    assert entry.version == 2
    assert entry.entry_id == entry_id
    assert entry.unique_id == "tunnelflight_Alice"
    assert entry.title == "My flying account"
    assert entry.data == {"username": "Alice", "password": "secret", "member_id": "123"}
    assert await hass.config_entries.async_unload(entry_id)


@pytest.mark.parametrize(("version", "expected"), [(2, True), (3, False)])
async def test_migration_versions(hass, version, expected):
    """Current data is accepted and future formats are never downgraded."""
    entry = MockConfigEntry(domain=DOMAIN, version=version, data={"username": "alice"})
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry) is expected
    assert entry.version == version
