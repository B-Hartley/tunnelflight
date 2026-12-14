"""Exercise actual Home Assistant entity platforms and registry compatibility."""

from copy import deepcopy
from datetime import UTC, date, datetime
from unittest.mock import patch

import pytest
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTime
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.tunnelflight.api import CannotConnect
from custom_components.tunnelflight.const import DOMAIN
from custom_components.tunnelflight.entity import account_date, flight_minutes
from tests.common import MockConfigEntry


async def _setup_entry(hass, config_entry, api_mock):
    """Load the real integration using one synthetic API client."""
    if hass.config_entries.async_get_entry(config_entry.entry_id) is None:
        config_entry.add_to_hass(hass)
    with patch("custom_components.tunnelflight.TunnelflightApi", return_value=api_mock):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    return config_entry.runtime_data


def _entity_id(hass, key="", domain="sensor", username="alice"):
    """Look up entities by their public registry identity, allowing custom IDs."""
    suffix = f"_{key}" if key else ""
    entity_id = er.async_get(hass).async_get_entity_id(
        domain, DOMAIN, f"{DOMAIN}_{username}{suffix}"
    )
    assert entity_id is not None
    return entity_id


async def test_fresh_setup_uses_correct_platforms_and_native_values(
    hass, config_entry, api_mock
):
    """A new account gets proper binary statuses and a numeric duration, without aliases."""
    await _setup_entry(hass, config_entry, api_mock)
    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, config_entry.entry_id)
    assert len(entries) == 8
    assert sum(entry.domain == "binary_sensor" for entry in entries) == 2

    for legacy_key in ("payment_status", "currency_flyer", "total_flight_time"):
        assert (
            registry.async_get_entity_id(
                "sensor", DOMAIN, f"tunnelflight_alice_{legacy_key}"
            )
            is None
        )
    for key in ("payment_status", "currency_flyer"):
        state = hass.states.get(_entity_id(hass, key, "binary_sensor"))
        assert state.state == "on"
        assert "device_class" not in state.attributes

    duration = hass.states.get(_entity_id(hass, "total_flight_time_minutes"))
    assert duration.state == "214"
    assert duration.attributes["device_class"] == SensorDeviceClass.DURATION
    assert duration.attributes["state_class"] == SensorStateClass.TOTAL
    assert duration.attributes["unit_of_measurement"] == UnitOfTime.MINUTES
    assert duration.attributes["hours_decimal"] == 3.57

    last_flight = hass.states.get(_entity_id(hass, "last_flight"))
    assert (
        last_flight.state
        == account_date(api_mock.get_user_data.return_value["last_flight"]).isoformat()
    )
    assert last_flight.attributes["device_class"] == SensorDeviceClass.DATE
    assert hass.states.get(_entity_id(hass, "dynamic_level")).state == "0"

    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, config_entry.entry_id), config_entry.entry_id
    )
    assert device is not None
    assert device.name == config_entry.title
    assert {entry.device_id for entry in entries} == {device.id}
    api_mock.get_user_data.assert_awaited_once()


async def test_unknown_values_are_not_false_or_zero(hass, config_entry, api_mock):
    """Null and malformed optional fields produce unknown states, never invented facts."""
    api_mock.get_user_data.return_value = {
        "payment_status": None,
        "paymentData": None,
        "currency_flyer": None,
        "total_flight_time": None,
        "total_flight_time_hours": None,
        "total_flight_time_minutes": None,
        "last_flight": "2026-13-01T00:00:00Z",
        "static_level": None,
        "dynamic_level": None,
        "formation_level": None,
        "skills_by_category": {},
    }
    coordinator = await _setup_entry(hass, config_entry, api_mock)
    registry_entries = er.async_entries_for_config_entry(
        er.async_get(hass), config_entry.entry_id
    )
    for entry in registry_entries:
        assert hass.states.get(entry.entity_id).state == STATE_UNKNOWN

    coordinator.async_set_updated_data(
        {
            **coordinator.data,
            "payment_status": "inactive",
            "currency_flyer": 0,
            "total_flight_time_total_minutes": 0,
            "static_level": 0,
        }
    )
    await hass.async_block_till_done()
    assert (
        hass.states.get(_entity_id(hass, "payment_status", "binary_sensor")).state
        == "off"
    )
    assert (
        hass.states.get(_entity_id(hass, "currency_flyer", "binary_sensor")).state
        == "off"
    )
    assert hass.states.get(_entity_id(hass, "total_flight_time_minutes")).state == "0"
    assert hass.states.get(_entity_id(hass, "static_level")).state == "0"


async def test_legacy_custom_entity_ids_and_disabled_state_survive(hass, api_mock):
    """Keep existing formatted/status sensors beside their correct replacements."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Family flyer",
        version=2,
        unique_id="tunnelflight_alice",
        data={
            "username": "AlIce",
            "password": "synthetic-password",
            "member_id": "123",
        },
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    old = {}
    for key, object_id, disabled_by in (
        ("payment_status", "my_membership", None),
        ("currency_flyer", "my_currency", er.RegistryEntryDisabler.USER),
        ("total_flight_time", "my_flight_clock", None),
    ):
        old[key] = registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"tunnelflight_AlIce_{key}",
            config_entry=entry,
            suggested_object_id=object_id,
            disabled_by=disabled_by,
        )
    registry.async_update_entity(
        old["payment_status"].entity_id, name="My custom status"
    )
    await _setup_entry(hass, entry, api_mock)

    payment = registry.async_get(old["payment_status"].entity_id)
    assert payment.name == "My custom status"
    assert payment.disabled_by is None
    assert hass.states.get(payment.entity_id).state == "on"
    assert hass.states.get(old["total_flight_time"].entity_id).state == "3:34 hours"
    assert (
        registry.async_get(old["currency_flyer"].entity_id).disabled_by
        == er.RegistryEntryDisabler.USER
    )
    assert hass.states.get(old["currency_flyer"].entity_id) is None
    assert (
        hass.states.get(
            _entity_id(hass, "total_flight_time_minutes", username="AlIce")
        ).state
        == "214"
    )
    for key in ("payment_status", "currency_flyer"):
        assert (
            hass.states.get(_entity_id(hass, key, "binary_sensor", "AlIce")).state
            == "on"
        )
    assert entry.data["username"] == "AlIce"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await _setup_entry(hass, entry, api_mock)
    assert hass.states.get(payment.entity_id).state == "on"
    assert hass.states.get(old["total_flight_time"].entity_id).state == "3:34 hours"


async def test_legacy_alias_requires_the_same_config_entry(
    hass, config_entry, api_mock
):
    """An unrelated account's registry record cannot enable an alias here."""
    other = MockConfigEntry(domain=DOMAIN, title="Other", data={})
    other.add_to_hass(hass)
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor", DOMAIN, "tunnelflight_alice_total_flight_time", config_entry=other
    )
    await _setup_entry(hass, config_entry, api_mock)
    entries = er.async_entries_for_config_entry(registry, config_entry.entry_id)
    assert len(entries) == 8
    assert "tunnelflight_alice_total_flight_time" not in {
        entry.unique_id for entry in entries
    }


async def test_category_updates_discovery_and_unload(
    hass, config_entry, api_mock, account_data
):
    """Skills reflect replaced snapshots and new categories are registered only once."""
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    category = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "tunnelflight_alice_skills_bodyflight",
        config_entry=config_entry,
        suggested_object_id="my_skills",
    )
    skill = {
        "id": 1,
        "name": "Synthetic skill",
        "status": "pending",
        "approval_date": None,
        "instructor": None,
    }
    api_mock.get_user_data.return_value = {
        **account_data,
        "skills_by_category": {"Bodyflight": [skill]},
    }
    coordinator = await _setup_entry(hass, config_entry, api_mock)
    assert hass.states.get(category.entity_id).state == "0/1"

    updated = deepcopy(coordinator.data)
    updated["skills_by_category"]["Bodyflight"][0].update(
        {
            "status": "open",
            "approval_date": "2026-12-02",
            "instructor": "Synthetic instructor",
        }
    )
    updated["skills_by_category"]["Advanced"] = []
    coordinator.async_set_updated_data(updated)
    await hass.async_block_till_done()
    state = hass.states.get(category.entity_id)
    assert state.state == "1/1"
    assert state.attributes["skills"][0]["completion_date"] == "2026-12-02"
    assert state.attributes["skills"][0]["instructor"] == "Synthetic instructor"
    advanced_id = _entity_id(hass, "skills_advanced")
    assert (
        registry.async_get(advanced_id).disabled_by
        == er.RegistryEntryDisabler.INTEGRATION
    )
    assert hass.states.get(advanced_id) is None

    coordinator.async_set_updated_data(deepcopy(updated))
    await hass.async_block_till_done()
    assert len(er.async_entries_for_config_entry(registry, config_entry.entry_id)) == 10

    coordinator.async_set_updated_data({**account_data, "skills_by_category": {}})
    await hass.async_block_till_done()
    assert hass.states.get(category.entity_id).state == STATE_UNAVAILABLE

    updated["skills_by_category"]["Bodyflight"][0]["approval_date"] = "invalid-date"
    coordinator.async_set_updated_data(updated)
    await hass.async_block_till_done()
    state = hass.states.get(category.entity_id)
    assert state.state == "1/1"
    assert state.attributes["skills"][0]["completion_date"] is None

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert not coordinator._listeners
    assert coordinator._shutdown_requested


async def test_failed_poll_makes_all_entities_unavailable_then_recovers(
    hass, config_entry, api_mock, account_data
):
    """Real platform states reflect failures instead of exposing stale success."""
    coordinator = await _setup_entry(hass, config_entry, api_mock)
    api_mock.get_user_data.side_effect = CannotConnect("unavailable")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    entries = er.async_entries_for_config_entry(
        er.async_get(hass), config_entry.entry_id
    )
    assert all(
        hass.states.get(entry.entity_id).state == STATE_UNAVAILABLE for entry in entries
    )

    api_mock.get_user_data.side_effect = None
    api_mock.get_user_data.return_value = {**account_data, "static_level": 3}
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(_entity_id(hass, "static_level")).state == "3"
    assert (
        hass.states.get(_entity_id(hass, "payment_status", "binary_sensor")).state
        == "on"
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("not a date", None),
        ("2026-13-01T00:00:00Z", None),
        ("2026-12-05", date(2026, 12, 5)),
        (0, date(1969, 12, 31)),
        (datetime(2026, 12, 5, 1, tzinfo=UTC), date(2026, 12, 4)),
        (float("inf"), None),
        ({}, None),
        (True, None),
    ],
)
def test_dates_use_home_assistant_timezone(value, expected):
    """Dates stay calendar dates; timestamps use HA's timezone instead of the host."""
    dt_util.set_default_time_zone(dt_util.get_time_zone("America/Los_Angeles"))
    assert account_date(value) == expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({}, None),
        ({"total_flight_time_total_minutes": None}, None),
        ({"total_flight_time_total_minutes": 0}, 0),
        ({"total_flight_time_total_minutes": 214}, 214),
        ({"total_flight_time_total_minutes": -1}, None),
        ({"total_flight_time_total_minutes": 120}, 120),
        ({"total_flight_time_total_minutes": "214"}, None),
        ({"total_flight_time_total_minutes": True}, None),
    ],
)
def test_duration_missing_zero_and_invalid(data, expected):
    """Missing or malformed duration never becomes an invented zero."""
    assert flight_minutes(data) == expected
