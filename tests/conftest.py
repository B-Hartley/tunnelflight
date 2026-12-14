"""Shared, synthetic Home Assistant fixtures."""

from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from custom_components.tunnelflight.const import DOMAIN
from tests.common import MockConfigEntry


@pytest.fixture(autouse=True)
def enable_custom_integration(enable_custom_integrations):
    """Allow the integration in the isolated HA test instance."""
    yield


@pytest.fixture
def account_data():
    """A synthetic, validated account snapshot."""
    return {
        "member_id": "123",
        "screen_name": "alice",
        "payment_status": "active",
        "payment_expiry_date": "2027-05-01",
        "currency_flyer": 1,
        "currency_renewal_date": "2027-04-01",
        "total_flight_time": "3:34",
        "total_flight_time_hours": 3,
        "total_flight_time_minutes": 34,
        "total_flight_time_total_minutes": 214,
        "last_flight": 1796817600,
        "static_level": 1,
        "dynamic_level": 0,
        "formation_level": 2,
        "static_level_status": "passed",
        "dynamic_level_status": "not_passed",
        "formation_level_status": "passed",
        "skills_by_category": {},
    }


@pytest.fixture
def config_entry():
    """A configured synthetic account."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="IBA Tunnelflight (alice)",
        unique_id="tunnelflight_alice",
        version=2,
        data={
            "username": "alice",
            "password": "synthetic-password",
            "member_id": "123",
        },
    )


@pytest.fixture
def api_mock(account_data):
    """A mock of the public API contract."""
    api = AsyncMock()
    api.member_id = "123"
    api.login.return_value = True
    api.get_user_data.return_value = deepcopy(account_data)
    api.get_tunnels.return_value = {
        248: {
            "title": "Synthetic tunnel",
            "country": "United Kingdom",
            "address_city": "Test city",
        }
    }
    api.log_flight_time.return_value = {"success": True}
    return api
