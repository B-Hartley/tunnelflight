"""Configure and reauthenticate an IBA account."""

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .account import create_account_session, normalize_username
from .api import AuthenticationError, CannotConnect, InvalidResponse, TunnelflightApi
from .const import CONF_MEMBER_ID, DEFAULT_NAME, DOMAIN

_LOGGER = logging.getLogger(__name__)

PASSWORD_FIELD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): TextSelector(),
        vol.Required(CONF_PASSWORD): PASSWORD_FIELD,
    }
)
REAUTH_SCHEMA = vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD_FIELD})


async def validate_account(
    hass: HomeAssistant,
    username: str,
    password: str,
    expected_member_id: str | None = None,
) -> str:
    """Validate credentials without affecting any loaded account's cookies."""
    session = create_account_session(hass, auto_cleanup=False)
    try:
        api = TunnelflightApi(
            username, password, session, expected_member_id=expected_member_id
        )
        await api.get_user_data()
        if api.member_id is None:
            raise InvalidResponse("IBA did not return a verified member identity")
        return api.member_id
    finally:
        session.detach()


class TunnelflightConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle account setup and password renewal."""

    VERSION = 2

    async def _async_validate(
        self, username: str, password: str, expected_member_id: str | None = None
    ) -> tuple[str | None, str | None]:
        """Turn safe API failure categories into recoverable form errors."""
        if not password:
            return None, "invalid_auth"
        try:
            member_id = await validate_account(
                self.hass, username, password, expected_member_id
            )
        except AuthenticationError:
            return None, "invalid_auth"
        except CannotConnect:
            return None, "cannot_connect"
        except InvalidResponse:
            return None, "invalid_response"
        except Exception:  # Unanticipated errors must not expose credentials.
            _LOGGER.error("Unexpected account validation failure")
            return None, "unknown"
        if expected_member_id is not None and member_id != str(expected_member_id):
            return None, "account_mismatch"
        return member_id, None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate a new account and reject existing canonical identities."""
        errors: dict[str, str] = {}
        if user_input is not None:
            username = normalize_username(user_input[CONF_USERNAME])
            if not username:
                errors[CONF_USERNAME] = "invalid_username"
            else:
                entries = self._async_current_entries()
                if any(
                    normalize_username(entry.data[CONF_USERNAME]) == username
                    for entry in entries
                ):
                    return self.async_abort(reason="already_configured")
                await self.async_set_unique_id(f"{DOMAIN}_{username}")
                self._abort_if_unique_id_configured()
                member_id, error = await self._async_validate(
                    username, user_input[CONF_PASSWORD]
                )
                if error is not None:
                    errors["base"] = error
                else:
                    if any(
                        str(entry.data.get(CONF_MEMBER_ID)) == member_id
                        for entry in self._async_current_entries()
                    ):
                        return self.async_abort(reason="already_configured")
                    return self.async_create_entry(
                        title=f"{DEFAULT_NAME} ({username})",
                        data={
                            CONF_USERNAME: username,
                            CONF_PASSWORD: user_input[CONF_PASSWORD],
                            CONF_MEMBER_ID: member_id,
                        },
                    )
        return self.async_show_form(
            step_id="user", data_schema=USER_SCHEMA, errors=errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start password renewal for the existing account."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Update credentials while preserving account and entity identities."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            member_id, error = await self._async_validate(
                entry.data[CONF_USERNAME],
                user_input[CONF_PASSWORD],
                entry.data.get(CONF_MEMBER_ID),
            )
            if error is not None:
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                        CONF_MEMBER_ID: member_id,
                    },
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            errors=errors,
            description_placeholders={"username": entry.data[CONF_USERNAME]},
        )
