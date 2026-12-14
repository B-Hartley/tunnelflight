"""Action validation, account isolation, honest results and privacy regressions."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, patch

import pytest
import voluptuous as vol
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.auth.models import Group
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, SupportsResponse
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.tunnelflight.api import (
    AuthenticationError,
    CannotConnect,
    InvalidResponse,
    TunnelflightApi,
    TunnelflightError,
    WriteOutcomeUnknown,
)
from custom_components.tunnelflight.const import DOMAIN
from custom_components.tunnelflight.services import async_setup_services
from tests.common import MockConfigEntry

FLIGHT = {"tunnel_id": 248, "time": 10}
ACTIONS = ("log_flight_time", "find_tunnels", "list_countries", "refresh_data")


@pytest.fixture(autouse=True)
def register_actions(hass):
    """Use Home Assistant's actual service registry and schema validation."""
    async_setup_services(hass)


@pytest.fixture
def notifications():
    """Observe compatibility notifications without creating unrelated HA state."""
    with patch(
        "custom_components.tunnelflight.services.persistent_notification.async_create"
    ) as notification:
        yield notification


@pytest.fixture
def add_account(hass):
    """Build synthetic entries with the public coordinator/API action contract."""

    def add(username="alice", *, loaded=True, runtime=True):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={"username": username, "password": "synthetic-password"},
            state=ConfigEntryState.LOADED if loaded else ConfigEntryState.NOT_LOADED,
        )
        entry.add_to_hass(hass)
        api = AsyncMock(spec=TunnelflightApi)
        api.log_flight_time.return_value = {"success": True}
        api.get_tunnels.return_value = {
            248: {
                "title": "Synthetic tunnel",
                "country": "United Kingdom",
                "address_city": "Test city",
            }
        }
        coordinator = SimpleNamespace(
            api=api,
            async_refresh=AsyncMock(),
            last_update_success=True,
            data={"total_flight_time_minutes": 12},
        )
        if runtime:
            entry.runtime_data = coordinator
        return entry, coordinator

    return add


async def call_action(hass, action, data=None, *, response=True, context=None):
    """Run a registered action exactly as an automation would."""
    return await hass.services.async_call(
        DOMAIN,
        action,
        data or {},
        blocking=True,
        return_response=response,
        context=context,
    )


def account_entity(hass, entry):
    """Register a real account entity for Home Assistant permission evaluation."""
    return er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, f"{entry.entry_id}_flight_time", config_entry=entry
    )


async def test_unknown_user_cannot_write(hass, add_account):
    """A stale or invalid user context cannot trigger an IBA request."""
    entry, coordinator = add_account()
    account_entity(hass, entry)
    with pytest.raises(UnknownUser):
        await call_action(
            hass, "log_flight_time", FLIGHT, context=Context(user_id="unknown-user")
        )
    assert coordinator.api.mock_calls == []


async def test_read_only_user_cannot_write(hass, hass_read_only_user, add_account):
    """Reading an account's entities does not authorize modifying its IBA logbook."""
    entry, coordinator = add_account()
    account_entity(hass, entry)
    with pytest.raises(Unauthorized):
        await call_action(
            hass,
            "log_flight_time",
            FLIGHT,
            context=Context(user_id=hass_read_only_user.id),
        )
    assert coordinator.api.mock_calls == []


@pytest.mark.parametrize("use_admin_context", [False, True])
async def test_system_and_admin_can_write_without_registered_entities(
    hass, hass_admin_user, add_account, use_admin_context
):
    """Trusted automation and admin calls remain available with disabled entities."""
    _, coordinator = add_account()
    context = Context(user_id=hass_admin_user.id) if use_admin_context else Context()
    result = await call_action(hass, "log_flight_time", FLIGHT, context=context)
    assert result["success"] is True
    coordinator.api.log_flight_time.assert_awaited_once()


@pytest.mark.parametrize("with_entity", [False, True])
async def test_standard_user_requires_control_of_a_registered_account_entity(
    hass, hass_read_only_user, add_account, with_entity
):
    """Normal users may write when their control policy covers the selected account."""
    hass_read_only_user.groups = [await hass.auth.async_get_group(GROUP_ID_USER)]
    assert not hass_read_only_user.is_admin
    entry, coordinator = add_account()
    if with_entity:
        account_entity(hass, entry)
    context = Context(user_id=hass_read_only_user.id)
    if with_entity:
        result = await call_action(hass, "log_flight_time", FLIGHT, context=context)
        assert result["success"] is True
        coordinator.api.log_flight_time.assert_awaited_once()
    else:
        with pytest.raises(Unauthorized):
            await call_action(hass, "log_flight_time", FLIGHT, context=context)
        assert coordinator.api.mock_calls == []


async def test_control_of_one_account_cannot_authorize_another(
    hass, hass_read_only_user, add_account
):
    """Permission checks must use the selected entry, not any entity in the domain."""
    first, alice = add_account("alice")
    second, bob = add_account("bob")
    alice_entity = account_entity(hass, first)
    account_entity(hass, second)
    hass_read_only_user.groups = [
        Group(
            name="Synthetic account permission",
            policy={
                "entities": {
                    "entity_ids": {
                        alice_entity.entity_id: {"read": True, "control": True}
                    }
                }
            },
        )
    ]
    context = Context(user_id=hass_read_only_user.id)
    with pytest.raises(Unauthorized):
        await call_action(
            hass, "log_flight_time", {**FLIGHT, "username": "bob"}, context=context
        )
    assert alice.api.mock_calls == []
    assert bob.api.mock_calls == []
    result = await call_action(
        hass, "log_flight_time", {**FLIGHT, "username": "alice"}, context=context
    )
    assert result["success"] is True
    alice.api.log_flight_time.assert_awaited_once()
    assert bob.api.mock_calls == []


async def test_target_unloaded_during_permission_check_cannot_write(
    hass, hass_admin_user, add_account
):
    """An awaited auth lookup must not leave a stale client eligible for writes."""
    entry, coordinator = add_account()

    def unload(_user_id):
        entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
        del entry.runtime_data
        return hass_admin_user

    with patch("homeassistant.auth.AuthManager.async_get_user", side_effect=unload):
        with pytest.raises(ServiceValidationError) as error:
            await call_action(
                hass,
                "log_flight_time",
                FLIGHT,
                context=Context(user_id=hass_admin_user.id),
            )
    assert error.value.translation_key == "account_not_loaded"
    assert coordinator.api.mock_calls == []


async def test_actions_registered_once_without_accounts(hass):
    """Action availability must not depend on loading or unloading an account."""
    with patch("homeassistant.core.ServiceRegistry.async_register") as register:
        async_setup_services(hass)
    register.assert_not_called()
    for action in ACTIONS:
        assert hass.services.has_service(DOMAIN, action)
        assert (
            hass.services.supports_response(DOMAIN, action) is SupportsResponse.OPTIONAL
        )
        with pytest.raises(ServiceValidationError) as error:
            await call_action(
                hass, action, FLIGHT if action == "log_flight_time" else {}
            )
        assert error.value.translation_key == "no_accounts"


@pytest.mark.parametrize("username", ["alexander", " ALEXANDER "])
async def test_username_selects_exact_account(hass, add_account, username):
    """A prefix collision can never send a flight to another account."""
    _, shorter = add_account("alex")
    target, selected = add_account("alexander")
    result = await call_action(
        hass, "log_flight_time", {**FLIGHT, "username": username}
    )
    assert result == {
        "success": True,
        "refreshed": True,
        "config_entry_id": target.entry_id,
    }
    selected.api.log_flight_time.assert_awaited_once_with(248, 10, "", ANY)
    selected.async_refresh.assert_awaited_once()
    shorter.api.log_flight_time.assert_not_awaited()


@pytest.mark.parametrize("selectors", [{}, {"username": "alice"}])
async def test_ignored_placeholder_is_not_an_account(hass, add_account, selectors):
    """Ignored discovery placeholders cannot affect account selection."""
    MockConfigEntry(domain=DOMAIN, source="ignore", data={}).add_to_hass(hass)
    entry, coordinator = add_account()
    result = await call_action(hass, "log_flight_time", {**FLIGHT, **selectors})
    assert result["config_entry_id"] == entry.entry_id
    coordinator.api.log_flight_time.assert_awaited_once()


@pytest.mark.parametrize(
    ("selectors", "key"),
    [
        ({"username": ""}, "invalid_account_selector"),
        ({"username": " \t "}, "invalid_account_selector"),
        ({"config_entry_id": " "}, "invalid_account_selector"),
        ({"username": "ali"}, "account_not_found"),
        ({"username": "alice.more"}, "account_not_found"),
        ({"username": "unknown"}, "account_not_found"),
        ({"config_entry_id": "missing"}, "account_not_found"),
    ],
)
async def test_rejects_invalid_targets_before_write(hass, add_account, selectors, key):
    """Blank, partial and unknown selectors must never fall back to an account."""
    _, coordinator = add_account()
    with pytest.raises(ServiceValidationError) as error:
        await call_action(hass, "log_flight_time", {**FLIGHT, **selectors})
    assert error.value.translation_key == key
    coordinator.api.log_flight_time.assert_not_awaited()
    coordinator.async_refresh.assert_not_awaited()


async def test_entry_selector_disambiguates_normalized_usernames(hass, add_account):
    """A stable entry ID can select between duplicate legacy usernames."""
    _, first = add_account("Alice")
    entry, second = add_account(" alice ")
    with pytest.raises(ServiceValidationError) as error:
        await call_action(hass, "log_flight_time", {**FLIGHT, "username": "alice"})
    assert error.value.translation_key == "account_ambiguous"
    first.api.log_flight_time.assert_not_awaited()
    second.api.log_flight_time.assert_not_awaited()
    result = await call_action(
        hass,
        "log_flight_time",
        {**FLIGHT, "username": "ALICE", "config_entry_id": entry.entry_id},
    )
    assert result["config_entry_id"] == entry.entry_id
    second.api.log_flight_time.assert_awaited_once()
    first.api.log_flight_time.assert_not_awaited()


async def test_conflicting_selectors_are_rejected(hass, add_account):
    """Both account selectors must identify the same configured account."""
    first, first_coordinator = add_account("alice")
    _, second_coordinator = add_account("bob")
    with pytest.raises(ServiceValidationError) as error:
        await call_action(
            hass,
            "log_flight_time",
            {**FLIGHT, "username": "bob", "config_entry_id": first.entry_id},
        )
    assert error.value.translation_key == "account_not_found"
    first_coordinator.api.log_flight_time.assert_not_awaited()
    second_coordinator.api.log_flight_time.assert_not_awaited()


async def test_missing_target_rejected_when_second_account_is_unloaded(
    hass, add_account
):
    """An outage must not silently change an otherwise ambiguous write target."""
    _, coordinator = add_account("alice")
    add_account("bob", loaded=False)
    with pytest.raises(ServiceValidationError) as error:
        await call_action(hass, "log_flight_time", FLIGHT)
    assert error.value.translation_key == "account_required"
    coordinator.api.log_flight_time.assert_not_awaited()


@pytest.mark.parametrize("account_options", [{"loaded": False}, {"runtime": False}])
async def test_unavailable_target_rejected(hass, add_account, account_options):
    """A configured entry is not necessarily a usable client."""
    _, coordinator = add_account(**account_options)
    with pytest.raises(ServiceValidationError) as error:
        await call_action(hass, "log_flight_time", FLIGHT)
    assert error.value.translation_key == "account_not_loaded"
    coordinator.api.log_flight_time.assert_not_awaited()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("time", 0),
        ("time", 121),
        ("time", 1.5),
        ("time", True),
        ("time", "1.5"),
        ("time", float("nan")),
        ("time", float("inf")),
        ("tunnel_id", -1),
        ("tunnel_id", None),
    ],
)
async def test_invalid_flight_data_never_reaches_api(hass, add_account, field, value):
    """Input validation must not truncate flight minutes or accept invalid IDs."""
    _, coordinator = add_account()
    with pytest.raises(vol.Invalid):
        await call_action(hass, "log_flight_time", {**FLIGHT, field: value})
    coordinator.api.log_flight_time.assert_not_awaited()


async def test_valid_write_accepts_integer_strings_and_no_service_tunnel_cap(
    hass, add_account
):
    """New API catalog IDs remain usable, and only the API confirms a write."""
    entry, coordinator = add_account()
    coordinator.api.log_flight_time.return_value = None
    result = await call_action(
        hass, "log_flight_time", {"tunnel_id": "1500", "time": "12"}
    )
    coordinator.api.log_flight_time.assert_awaited_once_with(1500, 12, "", ANY)
    assert result == {
        "success": True,
        "refreshed": True,
        "config_entry_id": entry.entry_id,
    }
    assert hass.states.async_all() == []


@pytest.mark.parametrize(
    ("date", "expected"),
    [
        ("2026-07-15T14:00:00", datetime(2026, 7, 15, 13, tzinfo=UTC)),
        ("2026-07-15T14:00:00+02:00", datetime(2026, 7, 15, 12, tzinfo=UTC)),
    ],
)
async def test_flight_date_uses_home_assistant_time_zone(
    hass, add_account, date, expected
):
    """Naive dates use the configured HA zone; explicit offsets remain authoritative."""
    await hass.config.async_set_time_zone("Europe/London")
    _, coordinator = add_account()
    await call_action(hass, "log_flight_time", {**FLIGHT, "entry_date": date})
    coordinator.api.log_flight_time.assert_awaited_once_with(248, 10, "", expected)


@pytest.mark.parametrize(
    ("failure", "key"),
    [
        (AuthenticationError, "action_auth_failed"),
        (CannotConnect, "action_cannot_connect"),
        (InvalidResponse, "action_invalid_response"),
        (WriteOutcomeUnknown, "write_outcome_unknown"),
        (TunnelflightError, "action_failed"),
    ],
)
async def test_api_failures_surface_safe_errors_without_refresh(
    hass, add_account, notifications, caplog, failure, key
):
    """Failures reach automations; upstream payloads and private comments do not leak."""
    entry, coordinator = add_account()
    upstream_secret = "synthetic-response-token-and-personal-data"
    comment = "synthetic-private-logbook-comment"
    coordinator.api.log_flight_time.side_effect = failure(upstream_secret)
    with patch.object(entry, "async_start_reauth") as reauth:
        with pytest.raises(HomeAssistantError) as error:
            await call_action(
                hass, "log_flight_time", {**FLIGHT, "comment": comment}, response=False
            )
        if failure is AuthenticationError:
            reauth.assert_called_once_with(hass)
        else:
            reauth.assert_not_called()
    assert error.value.translation_key == key
    assert upstream_secret not in str(error.value)
    if failure is WriteOutcomeUnknown:
        assert "Check your IBA logbook" in str(error.value)
    coordinator.async_refresh.assert_not_awaited()
    notifications.assert_not_called()
    integration_logs = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("custom_components.tunnelflight")
    )
    assert upstream_secret not in integration_logs
    assert comment not in integration_logs
    assert "synthetic-password" not in integration_logs


@pytest.mark.parametrize(
    "failure", ["unavailable", "exception", "unloaded", "reloaded"]
)
async def test_confirmed_write_remains_successful_after_refresh_failure(
    hass, add_account, failure
):
    """The caller must never be told to resubmit an already committed flight."""
    entry, coordinator = add_account()
    if failure == "unavailable":
        coordinator.last_update_success = False
    elif failure == "exception":
        coordinator.async_refresh.side_effect = UpdateFailed("synthetic failure")
    elif failure == "unloaded":

        def unload():
            entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
            del entry.runtime_data

        coordinator.async_refresh.side_effect = unload
    else:

        def reload():
            entry.runtime_data = SimpleNamespace(last_update_success=True)

        coordinator.async_refresh.side_effect = reload
    result = await call_action(hass, "log_flight_time", FLIGHT)
    assert result == {
        "success": True,
        "refreshed": False,
        "config_entry_id": entry.entry_id,
    }
    coordinator.api.log_flight_time.assert_awaited_once()
    assert hass.states.async_all() == []


async def test_confirmed_write_notification_warns_against_resubmission(
    hass, add_account, notifications
):
    """Legacy callers receive the same distinction between saved and refreshed."""
    _, coordinator = add_account()
    coordinator.last_update_success = False
    result = await call_action(hass, "log_flight_time", FLIGHT, response=False)
    assert result is None
    assert "Do not submit the same flight again" in notifications.call_args.args[1]
    coordinator.api.log_flight_time.assert_awaited_once()


@pytest.fixture
def catalog():
    """Synthetic catalog with sorting, matching and optional-field edge cases."""
    return {
        7: {"title": "Zulu", "country": "United Kingdom", "address_city": "Test city"},
        3: {"title": "alpha", "country": "France", "address_city": "Test city"},
        2: {"title": "Beta", "country": "United Kingdom", "address_city": "Elsewhere"},
        9: {"title": "No location", "country": "", "address_city": None},
    }


async def test_catalog_uses_first_loaded_account_and_returns_sorted_matches(
    hass, add_account, catalog, notifications
):
    """Shared reads may use any loaded account and produce useful automation data."""
    _, unavailable = add_account("unloaded", loaded=False)
    _, selected = add_account("alice")
    selected.api.get_tunnels.return_value = catalog
    result = await call_action(hass, "find_tunnels", {"search_term": " TEST CITY "})
    assert result == {
        "count": 2,
        "tunnels": [
            {"id": 3, "title": "alpha", "country": "France", "city": "Test city"},
            {
                "id": 7,
                "title": "Zulu",
                "country": "United Kingdom",
                "city": "Test city",
            },
        ],
    }
    unavailable.api.get_tunnels.assert_not_awaited()
    notifications.assert_not_called()


async def test_catalog_country_filter_and_explicit_account(hass, add_account, catalog):
    """Country matching and account targeting both apply to catalog requests."""
    _, first = add_account("alice")
    entry, selected = add_account("bob")
    selected.api.get_tunnels.return_value = catalog
    result = await call_action(
        hass,
        "find_tunnels",
        {
            "search_term": "BE",
            "country": " KINGDOM ",
            "config_entry_id": entry.entry_id,
        },
    )
    assert result == {
        "count": 1,
        "tunnels": [
            {"id": 2, "title": "Beta", "country": "United Kingdom", "city": "Elsewhere"}
        ],
    }
    first.api.get_tunnels.assert_not_awaited()


async def test_empty_search_and_country_results_are_valid(hass, add_account):
    """Empty validated catalogs are successful results, not fabricated failures."""
    _, coordinator = add_account()
    coordinator.api.get_tunnels.return_value = {}
    assert await call_action(hass, "find_tunnels") == {"tunnels": [], "count": 0}
    assert await call_action(hass, "list_countries") == {"countries": [], "count": 0}


async def test_countries_are_unique_and_sorted(hass, add_account, catalog):
    """Repeated country names do not create duplicate response entries."""
    _, coordinator = add_account()
    coordinator.api.get_tunnels.return_value = catalog
    assert await call_action(hass, "list_countries") == {
        "countries": ["France", "United Kingdom"],
        "count": 2,
    }


@pytest.mark.parametrize("action", ["find_tunnels", "list_countries"])
async def test_catalog_rejects_unloaded_accounts(hass, add_account, action):
    """Catalog queries cannot create new clients for unloaded accounts."""
    _, coordinator = add_account(loaded=False)
    with pytest.raises(ServiceValidationError) as error:
        await call_action(hass, action)
    assert error.value.translation_key == "account_not_loaded"
    coordinator.api.get_tunnels.assert_not_awaited()


async def test_catalog_errors_are_action_errors(hass, add_account, notifications):
    """Catalog failure must not look like an empty successful search."""
    _, coordinator = add_account()
    coordinator.api.get_tunnels.side_effect = CannotConnect("synthetic failure")
    with pytest.raises(HomeAssistantError) as error:
        await call_action(hass, "find_tunnels", response=False)
    assert error.value.translation_key == "action_cannot_connect"
    notifications.assert_not_called()


async def test_catalog_compatibility_notification_is_bounded(
    hass, add_account, notifications
):
    """Large catalogs have a readable notification; automation data remains complete."""
    _, coordinator = add_account()
    coordinator.api.get_tunnels.return_value = {
        number: {
            "title": f"Tunnel {number:02}",
            "country": "Testland",
            "address_city": "",
        }
        for number in range(1, 26)
    }
    result = await call_action(hass, "find_tunnels", response=False)
    assert result is None
    message = notifications.call_args.args[1]
    assert "Showing 20 of 25 matches" in message
    assert "Tunnel 20" in message
    assert "Tunnel 21" not in message
    assert (await call_action(hass, "find_tunnels"))["count"] == 25


async def test_refresh_reports_partial_failure_in_response(
    hass, add_account, notifications
):
    """Refresh data reports failed polls even when a coordinator retains old data."""
    first, successful = add_account("alice")
    second, failed = add_account("bob")
    third, unloaded = add_account("charlie", loaded=False)
    failed.last_update_success = False
    result = await call_action(hass, "refresh_data")
    assert result == {
        "success": False,
        "refreshed": 1,
        "failed": 2,
        "accounts": [
            {"config_entry_id": first.entry_id, "success": True},
            {"config_entry_id": second.entry_id, "success": False},
            {"config_entry_id": third.entry_id, "success": False},
        ],
    }
    successful.async_refresh.assert_awaited_once()
    failed.async_refresh.assert_awaited_once()
    unloaded.async_refresh.assert_not_awaited()
    notifications.assert_not_called()


async def test_refresh_without_response_raises_on_partial_failure(
    hass, add_account, notifications
):
    """Legacy automation callers get an action error when any account failed."""
    _, successful = add_account("alice")
    _, failed = add_account("bob")
    failed.async_refresh.side_effect = UpdateFailed("synthetic refresh failure")
    with pytest.raises(HomeAssistantError) as error:
        await call_action(hass, "refresh_data", response=False)
    assert error.value.translation_key == "refresh_failed"
    assert error.value.translation_placeholders == {"refreshed": "1", "failed": "1"}
    successful.async_refresh.assert_awaited_once()
    notifications.assert_not_called()


async def test_refresh_selected_account_without_data_change_is_successful(
    hass, add_account
):
    """Unchanged data can still be a successful poll; no hashes infer HTTP status."""
    _, first = add_account("alice")
    entry, selected = add_account("bob")
    result = await call_action(hass, "refresh_data", {"username": " BOB "})
    assert result == {
        "success": True,
        "refreshed": 1,
        "failed": 0,
        "accounts": [{"config_entry_id": entry.entry_id, "success": True}],
    }
    first.async_refresh.assert_not_awaited()
    selected.async_refresh.assert_awaited_once()


async def test_partial_skills_refresh_reports_incomplete_account(hass, add_account):
    entry, coordinator = add_account()
    coordinator.data["skills_levels_available"] = False
    result = await call_action(hass, "refresh_data")
    assert result == {
        "success": False,
        "refreshed": 0,
        "failed": 1,
        "accounts": [
            {
                "config_entry_id": entry.entry_id,
                "success": False,
                "unavailable_sections": ["skills_levels"],
            }
        ],
    }


async def test_partial_refresh_does_not_undo_confirmed_write(
    hass, add_account, notifications
):
    entry, coordinator = add_account()
    coordinator.data["logbook_skills_available"] = False
    result = await call_action(hass, "log_flight_time", FLIGHT)
    assert result == {
        "success": True,
        "refreshed": False,
        "config_entry_id": entry.entry_id,
        "unavailable_sections": ["logbook_skills"],
    }
    coordinator.api.log_flight_time.assert_awaited_once()
    await call_action(hass, "log_flight_time", FLIGHT, response=False)
    assert "some skills data is unavailable" in notifications.call_args.args[1]
    assert "Do not submit the same flight again" in notifications.call_args.args[1]


async def test_lapsed_membership_refresh_notifies_without_error(
    hass, add_account, notifications
):
    _, coordinator = add_account()
    coordinator.data["skills_levels_available"] = False
    assert await call_action(hass, "refresh_data", response=False) is None
    assert "membership payment" in notifications.call_args.args[1]
    coordinator.async_refresh.assert_awaited_once()
