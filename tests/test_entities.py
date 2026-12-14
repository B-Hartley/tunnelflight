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
        assert "icon" not in state.attributes
        assert registry.async_get(state.entity_id).translation_key == key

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
    state = hass.states.get(category.entity_id)
    assert state.state == "0/1"
    assert state.attributes["friendly_name"].endswith(" Bodyflight skills")
    assert "icon" not in state.attributes
    assert registry.async_get(category.entity_id).translation_key == "skills_category"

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
    assert registry.async_get(advanced_id).translation_key == "skills_category"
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
        (date(2026, 12, 5), date(2026, 12, 5)),
        ("2026-12-05T01:00:00+02:00", date(2026, 12, 4)),
        (0, date(1969, 12, 31)),
        (datetime(2026, 12, 5, 1, tzinfo=UTC), date(2026, 12, 4)),
        (datetime(2026, 12, 5, 1), date(2026, 12, 4)),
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


@pytest.mark.parametrize(
    ("profile_names", "profile_countries", "expected_name", "expected_country"),
    [
        (
            {"real_name": "Account owner", "name": "Unused legacy name"},
            {"tunnel_country": "United Kingdom", "country": "Unused country"},
            "Account owner",
            "United Kingdom",
        ),
        (
            {"real_name": None, "name": "Legacy account owner"},
            {"tunnel_country": None, "country": "Ireland"},
            "Legacy account owner",
            "Ireland",
        ),
        (
            {"real_name": "", "name": "", "user_real_name": "Alternate account owner"},
            {"tunnel_country": "", "country": "France"},
            "Alternate account owner",
            "France",
        ),
    ],
)
async def test_profile_metadata_fallbacks_keep_the_published_attributes(
    hass,
    config_entry,
    api_mock,
    account_data,
    profile_names,
    profile_countries,
    expected_name,
    expected_country,
):
    """Preserve useful alternate profile fields without exposing extra provider data."""
    api_mock.get_user_data.return_value = {
        **account_data,
        **profile_names,
        **profile_countries,
        "role_name": "Instructor",
        "email": "synthetic@example.invalid",
        "tunnel_name": "Synthetic tunnel",
        "join_date": "2020-01-02",
        "last_flight": "2026-02-31T00:00:00Z",
        "currency_flyer": True,
        "currency_instructor": "awaiting_review",
        "currency_coach": 0,
        "token": "synthetic-private-token",
        "internal_account_details": {"private": "synthetic-private-value"},
    }
    coordinator = await _setup_entry(hass, config_entry, api_mock)
    state = hass.states.get(_entity_id(hass))
    expected = {
        "member_id": "123",
        "role_name": "Instructor",
        "username": "alice",
        "email": "synthetic@example.invalid",
        "real_name": expected_name,
        "tunnel": "Synthetic tunnel",
        "country": expected_country,
        "join_date": "2020-01-02",
        "last_flight": None,
        "currency_flyer": "current",
        "currency_instructor": "unknown",
        "currency_coach": "not_current",
    }
    assert {key: state.attributes[key] for key in expected} == expected
    assert "token" not in state.attributes
    assert "internal_account_details" not in state.attributes
    assert "synthetic-private" not in str(state.attributes)

    coordinator.async_set_updated_data({**coordinator.data, "role_name": "Flyer"})
    await hass.async_block_till_done()
    attributes = hass.states.get(state.entity_id).attributes
    assert attributes["currency_flyer"] == "current"
    assert "currency_instructor" not in attributes
    assert "currency_coach" not in attributes


@pytest.mark.parametrize("discipline", ["static", "dynamic", "formation"])
async def test_pending_skill_details_and_invalid_level_recovery(
    hass, config_entry, api_mock, account_data, discipline
):
    """Pending approval remains visible and malformed levels cannot look like a pass."""
    api_mock.get_user_data.return_value = {
        **account_data,
        discipline: "Level 2",
        f"{discipline}_level": 2,
        f"{discipline}_level_status": "pending",
        f"{discipline}_pending": True,
        "level1": "Yes",
        "level1_pending": False,
    }
    coordinator = await _setup_entry(hass, config_entry, api_mock)
    entity_id = _entity_id(hass, f"{discipline}_level")
    state = hass.states.get(entity_id)
    assert state.state == "2"
    for key, value in {
        "status": "pending",
        "raw_value": "Level 2",
        "pending": True,
        "level1": "Yes",
        "level1_pending": False,
    }.items():
        assert state.attributes[key] == value

    for malformed_level in (True, -1, "2"):
        coordinator.async_set_updated_data(
            {
                **account_data,
                f"{discipline}_level": malformed_level,
                f"{discipline}_level_status": None,
                f"{discipline}_pending": None,
            }
        )
        await hass.async_block_till_done()
        state = hass.states.get(entity_id)
        assert state.state == STATE_UNKNOWN
        assert "status" not in state.attributes
        assert "pending" not in state.attributes
        assert "raw_value" not in state.attributes

    coordinator.async_set_updated_data(
        {
            **account_data,
            f"{discipline}_level": 0,
            f"{discipline}_level_status": "not_passed",
            f"{discipline}_pending": False,
        }
    )
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.state == "0"
    assert state.attributes["status"] == "not_passed"
    assert state.attributes["pending"] is False


async def test_legacy_aliases_share_unknown_status_and_expiry_recovery(
    hass, config_entry, api_mock, account_data, freezer
):
    """Existing automations see the same status transitions as replacement entities."""
    freezer.move_to("2026-12-14T12:00:00Z")
    dt_util.set_default_time_zone(UTC)
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    aliases = {
        key: registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"tunnelflight_alice_{key}",
            config_entry=config_entry,
            suggested_object_id=f"existing_{key}",
        ).entity_id
        for key in ("payment_status", "currency_flyer", "total_flight_time")
    }
    coordinator = await _setup_entry(hass, config_entry, api_mock)

    coordinator.async_set_updated_data(
        {
            **account_data,
            "payment_status": "awaiting_review",
            "payment_expiry_date": "not a date",
            "currency_flyer": 7,
            "currency_renewal_date": None,
            "total_flight_time_total_minutes": None,
        }
    )
    await hass.async_block_till_done()
    for key in ("payment_status", "currency_flyer"):
        for entity_id in (aliases[key], _entity_id(hass, key, "binary_sensor")):
            state = hass.states.get(entity_id)
            assert state.state == STATE_UNKNOWN
            assert "expiry_date" not in state.attributes
            assert "days_remaining" not in state.attributes
    assert hass.states.get(aliases["total_flight_time"]).state == STATE_UNKNOWN
    assert (
        "total_minutes" not in hass.states.get(aliases["total_flight_time"]).attributes
    )

    coordinator.async_set_updated_data(
        {
            **account_data,
            "payment_status": None,
            "payment_expiry_date": None,
            "paymentData": {
                "paymentStatus": "Expired",
                "nextDate": "2027-01-15",
            },
            "currency_flyer": None,
            "flyer_currency_status": "not current",
            "currency_renewal_date": None,
            "currency_renewal_date_flyer": "2027-01-16",
            "total_flight_time_total_minutes": 0,
        }
    )
    await hass.async_block_till_done()
    assert hass.states.get(_entity_id(hass)).state == "expired"
    for key, expiry, days in (
        ("payment_status", "2027-01-15", 32),
        ("currency_flyer", "2027-01-16", 33),
    ):
        for entity_id in (aliases[key], _entity_id(hass, key, "binary_sensor")):
            state = hass.states.get(entity_id)
            assert state.state == "off"
            assert state.attributes["expiry_date"] == expiry
            assert state.attributes["days_remaining"] == days
    duration = hass.states.get(aliases["total_flight_time"])
    assert duration.state == "0:00 hours"
    assert duration.attributes["total_minutes"] == 0
    assert duration.attributes["hours_decimal"] == 0

    coordinator.async_set_updated_data(account_data)
    await hass.async_block_till_done()
    assert hass.states.get(aliases["payment_status"]).state == "on"
    assert hass.states.get(aliases["currency_flyer"]).state == "on"
    assert hass.states.get(aliases["total_flight_time"]).state == "3:34 hours"
    assert len(er.async_entries_for_config_entry(registry, config_entry.entry_id)) == 11


@pytest.mark.parametrize(
    "categories",
    [None, {"Bodyflight": None}, {"Bodyflight": ["not a skill record"]}],
)
async def test_malformed_category_recovers_without_losing_registry_identity(
    hass, config_entry, api_mock, account_data, categories
):
    """A broken category becomes unavailable and can recover with empty or new skills."""
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    registered = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "tunnelflight_alice_skills_bodyflight",
        config_entry=config_entry,
        suggested_object_id="custom_bodyflight_progress",
    )
    skill = {"name": "Synthetic skill", "status": "open", "approval_date": None}
    api_mock.get_user_data.return_value = {
        **account_data,
        "skills_by_category": {"Bodyflight": [skill]},
    }
    coordinator = await _setup_entry(hass, config_entry, api_mock)
    assert hass.states.get(registered.entity_id).state == "1/1"

    coordinator.async_set_updated_data(
        {**account_data, "skills_by_category": categories}
    )
    await hass.async_block_till_done()
    assert hass.states.get(registered.entity_id).state == STATE_UNAVAILABLE
    assert hass.states.get(_entity_id(hass)).state == "active"

    coordinator.async_set_updated_data(
        {**account_data, "skills_by_category": {"Bodyflight": []}}
    )
    await hass.async_block_till_done()
    empty = hass.states.get(registered.entity_id)
    assert empty.state == "0/0"
    assert empty.attributes["skills"] == []
    assert empty.attributes["skills_count"] == 0

    coordinator.async_set_updated_data(
        {**account_data, "skills_by_category": {"Bodyflight": [skill]}}
    )
    await hass.async_block_till_done()
    assert hass.states.get(registered.entity_id).state == "1/1"
    assert _entity_id(hass, "skills_bodyflight") == registered.entity_id
    assert len(er.async_entries_for_config_entry(registry, config_entry.entry_id)) == 9


@pytest.mark.parametrize(
    ("title", "data_name", "options", "expected_name"),
    [
        ("Entry name", "Legacy name", {"name": "Selected name"}, "Selected name"),
        ("Entry name", "Legacy name", {}, "Legacy name"),
        ("", None, {}, "IBA Tunnelflight"),
    ],
)
async def test_account_metadata_fallbacks_share_one_device(
    hass, api_mock, title, data_name, options, expected_name
):
    """Every platform uses the same complete account name and stable device identity."""
    data = {"username": "alice", "password": "synthetic-password", "member_id": "123"}
    if data_name is not None:
        data["name"] = data_name
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        title=title,
        unique_id="tunnelflight_alice",
        data=data,
        options=options,
    )
    await _setup_entry(hass, entry, api_mock)
    devices = dr.async_get(hass)
    device = devices.async_get_device_by_identifier(
        (DOMAIN, entry.entry_id), entry.entry_id
    )
    assert device.name == expected_name
    assert device.manufacturer == "International Bodyflight Association"
    assert device.model == "Tunnelflight Account"
    entries = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert len(entries) == 8
    assert {entity.device_id for entity in entries} == {device.id}
    assert (
        hass.states.get(_entity_id(hass)).attributes["friendly_name"] == expected_name
    )

    devices.async_update_device(device.id, name_by_user="Family flying account")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await _setup_entry(hass, entry, api_mock)
    assert devices.async_get(device.id).name_by_user == "Family flying account"
    assert (
        hass.states.get(_entity_id(hass)).attributes["friendly_name"]
        == "Family flying account"
    )
    assert {
        entity.entity_id
        for entity in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    } == {entity.entity_id for entity in entries}


async def test_partial_skills_refresh_preserves_profile_and_recovers(
    hass, config_entry, api_mock, account_data
):
    """An optional section can recover without changing any registered entity ID."""
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    category = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "tunnelflight_alice_skills_bodyflight",
        config_entry=config_entry,
        suggested_object_id="my_skills",
    )
    api_mock.get_user_data.return_value = {
        **account_data,
        "skills_by_category": {"Bodyflight": []},
    }
    coordinator = await _setup_entry(hass, config_entry, api_mock)
    assert hass.states.get(category.entity_id).state == "0/0"
    skill = _entity_id(hass, "static_level")
    duration = _entity_id(hass, "total_flight_time_minutes")
    api_mock.get_user_data.return_value = {
        **account_data,
        "skills_levels_available": False,
        "logbook_skills_available": False,
        "skills_by_category": None,
        "total_flight_time_total_minutes": 220,
    }
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(skill).state == STATE_UNAVAILABLE
    assert hass.states.get(category.entity_id).state == STATE_UNAVAILABLE
    assert hass.states.get(duration).state == "220"
    assert coordinator.last_update_success
    api_mock.get_user_data.return_value = {
        **account_data,
        "skills_levels_available": True,
        "skills_by_category": {"Bodyflight": []},
    }
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(skill).state == "1"
    assert hass.states.get(category.entity_id).state == "0/0"
    assert _entity_id(hass, "static_level") == skill
