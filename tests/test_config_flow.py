"""Exercise real Home Assistant account flows and recovery after every error."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from custom_components.tunnelflight.api import (
    AuthenticationError,
    CannotConnect,
    InvalidResponse,
)
from custom_components.tunnelflight.config_flow import validate_account
from custom_components.tunnelflight.const import DOMAIN
from tests.common import MockConfigEntry

VALIDATE = "custom_components.tunnelflight.config_flow.validate_account"
SETUP = "custom_components.tunnelflight.async_setup_entry"
INPUT = {"username": " Alice ", "password": "synthetic-password"}


async def start_flow(hass):
    """Start the integration through HA's actual flow manager."""
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def test_user_form_and_create(hass):
    """Successful validation stores the canonical username and verified identity."""
    result = await start_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}
    assert result["data_schema"]({"username": "alice", "password": "secret"})
    with (
        patch(VALIDATE, return_value="123") as validate,
        patch(SETUP, return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], INPUT
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "IBA Tunnelflight (alice)"
    assert result["data"] == {
        "username": "alice",
        "password": "synthetic-password",
        "member_id": "123",
    }
    assert result["result"].unique_id == "tunnelflight_alice"
    validate.assert_awaited_once_with(hass, "alice", "synthetic-password", None)


@pytest.mark.parametrize(
    ("user_input", "failure", "expected"),
    [
        (
            {"username": "   ", "password": "secret"},
            None,
            {"username": "invalid_username"},
        ),
        ({"username": "alice", "password": ""}, None, {"base": "invalid_auth"}),
        (
            INPUT,
            AuthenticationError("private synthetic details"),
            {"base": "invalid_auth"},
        ),
        (INPUT, CannotConnect("private synthetic details"), {"base": "cannot_connect"}),
        (
            INPUT,
            InvalidResponse("private synthetic details"),
            {"base": "invalid_response"},
        ),
        (INPUT, RuntimeError("private synthetic details"), {"base": "unknown"}),
    ],
)
async def test_user_errors_recover(hass, caplog, user_input, failure, expected):
    """Every user-facing failure can be corrected in the same flow."""
    result = await start_flow(hass)
    with patch(VALIDATE, side_effect=failure, return_value="123"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == expected
    assert "private synthetic details" not in caplog.text
    with patch(VALIDATE, return_value="123"), patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], INPUT
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "tunnelflight_alice"


@pytest.mark.parametrize(
    ("username", "unique_id"),
    [
        ("alice", "tunnelflight_alice"),
        (" ALICE ", "tunnelflight_ ALICE "),
        ("older_alias", "tunnelflight_alice"),
    ],
)
async def test_duplicate_username_or_identity(hass, username, unique_id):
    """Legacy spelling and canonical unique IDs cannot create duplicate accounts."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=unique_id,
        data={"username": username, "password": "secret", "member_id": "123"},
    ).add_to_hass(hass)
    result = await start_flow(hass)
    with patch(VALIDATE) as validate:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], INPUT
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    validate.assert_not_called()


async def test_duplicate_verified_member(hass, config_entry):
    """An alternative login for an existing verified member is rejected."""
    config_entry.add_to_hass(hass)
    result = await start_flow(hass)
    with patch(VALIDATE, return_value="123"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "alice_alias", "password": "secret"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_duplicate_member_added_while_validating(hass, config_entry):
    """Recheck configured identities after validation yields to another flow."""

    async def validate(*args):
        config_entry.add_to_hass(hass)
        return "123"

    result = await start_flow(hass)
    with patch(VALIDATE, side_effect=validate):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": "alice_alias", "password": "secret"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("failure", "member_id", "expected"),
    [
        (AuthenticationError("private synthetic details"), "123", "invalid_auth"),
        (CannotConnect("private synthetic details"), "123", "cannot_connect"),
        (InvalidResponse("private synthetic details"), "123", "invalid_response"),
        (RuntimeError("private synthetic details"), "123", "unknown"),
        (None, "999", "account_mismatch"),
    ],
)
async def test_reauth_errors_then_recover(
    hass, config_entry, caplog, failure, member_id, expected
):
    """Reauthentication updates the original entry only after identity validation."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_REAUTH,
            "entry_id": config_entry.entry_id,
        },
        data=config_entry.data,
    )
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["username"] == "alice"
    with patch(VALIDATE, side_effect=failure, return_value=member_id):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"password": "new-password"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected}
    assert config_entry.data["password"] == "synthetic-password"
    assert "private synthetic details" not in caplog.text
    with (
        patch(VALIDATE, return_value="123") as validate,
        patch.object(hass.config_entries, "async_reload", return_value=True) as reload,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"password": "new-password"}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.unique_id == "tunnelflight_alice"
    assert config_entry.data["member_id"] == "123"
    assert config_entry.data["password"] == "new-password"
    validate.assert_awaited_once_with(hass, "alice", "new-password", "123")
    reload.assert_awaited_once_with(config_entry.entry_id)


@pytest.mark.parametrize(
    "failure", [None, CannotConnect("unavailable"), asyncio.CancelledError()]
)
async def test_validation_session_cleanup(hass, account_data, failure):
    """Flow sessions are detached on success, failure and cancellation."""
    session = MagicMock()
    api = AsyncMock()
    api.member_id = "123"
    api.get_user_data.return_value = account_data
    api.get_user_data.side_effect = failure
    with (
        patch(
            "custom_components.tunnelflight.config_flow.create_account_session",
            return_value=session,
        ),
        patch(
            "custom_components.tunnelflight.config_flow.TunnelflightApi",
            return_value=api,
        ) as factory,
    ):
        if failure is None:
            assert await validate_account(hass, "alice", "secret", "123") == "123"
        else:
            with pytest.raises(type(failure)):
                await validate_account(hass, "alice", "secret", "123")
    factory.assert_called_once_with(
        "alice", "secret", session, expected_member_id="123"
    )
    session.detach.assert_called_once()
    session.close.assert_not_called()


@pytest.mark.parametrize("member_id", ["123", None])
async def test_validation_uses_canonical_identity(hass, account_data, member_id):
    """Use the API's verified identity instead of a raw, zero-padded profile ID."""
    session = MagicMock()
    api = AsyncMock()
    api.member_id = member_id
    api.get_user_data.return_value = {**account_data, "member_id": "00123"}
    with (
        patch(
            "custom_components.tunnelflight.config_flow.create_account_session",
            return_value=session,
        ),
        patch(
            "custom_components.tunnelflight.config_flow.TunnelflightApi",
            return_value=api,
        ),
    ):
        if member_id is None:
            with pytest.raises(InvalidResponse):
                await validate_account(hass, "alice", "secret")
        else:
            assert await validate_account(hass, "alice", "secret") == "123"
    session.detach.assert_called_once()
