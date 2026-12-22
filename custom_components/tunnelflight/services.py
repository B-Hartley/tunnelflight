"""Account-scoped actions for IBA Tunnelflight."""

from __future__ import annotations

from collections.abc import Awaitable, Mapping
from datetime import datetime
from functools import partial
from html import escape
from typing import TYPE_CHECKING, Any, cast

import probatio as vol
from homeassistant.auth.permissions.const import CAT_ENTITIES, POLICY_CONTROL
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_USERNAME
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonObjectType

from .account import normalize_username
from .api import (
    AuthenticationError,
    CannotConnect,
    InvalidResponse,
    TunnelflightError,
    WriteOutcomeUnknown,
    unavailable_sections,
)
from .const import DOMAIN

if TYPE_CHECKING:
    from .coordinator import TunnelflightConfigEntry

CONF_CONFIG_ENTRY_ID = "config_entry_id"
SERVICE_LOG_TIME = "log_flight_time"
SERVICE_FIND_TUNNELS = "find_tunnels"
SERVICE_LIST_COUNTRIES = "list_countries"
SERVICE_REFRESH_DATA = "refresh_data"


def _whole_number(value: Any) -> int:
    """Accept integral action inputs without silently rounding flight time."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise vol.Invalid("Expected a whole number")
    try:
        result = int(value)
    except (ValueError, OverflowError) as err:
        raise vol.Invalid("Expected a whole number") from err
    if isinstance(value, float) and result != value:
        raise vol.Invalid("Expected a whole number")
    return result


ACCOUNT_FIELDS: dict[object, object] = {
    vol.Optional(CONF_CONFIG_ENTRY_ID): cv.string,
    vol.Optional(CONF_USERNAME): cv.string,
}
SERVICE_LOG_TIME_SCHEMA = vol.Schema(
    {
        **ACCOUNT_FIELDS,
        vol.Required("tunnel_id"): vol.All(_whole_number, vol.Range(min=1)),
        vol.Required("time"): vol.All(_whole_number, vol.Range(min=1, max=120)),
        vol.Optional("comment", default=""): cv.string,
        vol.Optional("entry_date"): cv.datetime,
    }
)
SERVICE_FIND_TUNNELS_SCHEMA = vol.Schema(
    {
        **ACCOUNT_FIELDS,
        vol.Optional("search_term", default=""): cv.string,
        vol.Optional("country", default=""): cv.string,
    }
)
SERVICE_ACCOUNT_SCHEMA = vol.Schema(ACCOUNT_FIELDS)


@callback
def _validation_error(key: str, message: str) -> ServiceValidationError:
    """Build a translated validation error without echoing account input."""
    return ServiceValidationError(
        message, translation_domain=DOMAIN, translation_key=key
    )


@callback
def _entries(hass: HomeAssistant) -> list[TunnelflightConfigEntry]:
    """Read the current entries instead of retaining account credentials."""
    return cast(
        "list[TunnelflightConfigEntry]",
        hass.config_entries.async_entries(DOMAIN, include_ignore=False),
    )


@callback
def _is_loaded(entry: TunnelflightConfigEntry) -> bool:
    """An entry must be loaded and own runtime data before actions use it."""
    return entry.state is ConfigEntryState.LOADED and hasattr(entry, "runtime_data")


@callback
def _select_entry(
    hass: HomeAssistant, data: Mapping[str, Any], *, catalog: bool = False
) -> TunnelflightConfigEntry:
    """Select exactly one account; only shared-catalog reads may pick any account."""
    entries = _entries(hass)
    if not entries:
        raise _validation_error("no_accounts", "Configure an IBA account first.")

    entry_id = data.get(CONF_CONFIG_ENTRY_ID)
    username = data.get(CONF_USERNAME)
    if entry_id is not None:
        entry_id = entry_id.strip()
        if not entry_id:
            raise _validation_error(
                "invalid_account_selector", "The account selector cannot be blank."
            )
        entries = [entry for entry in entries if entry.entry_id == entry_id]
    if username is not None:
        username = normalize_username(username)
        if not username:
            raise _validation_error(
                "invalid_account_selector", "The username cannot be blank."
            )
        entries = [
            entry
            for entry in entries
            if normalize_username(entry.data[CONF_USERNAME]) == username
        ]

    has_target = entry_id is not None or username is not None
    if catalog and not has_target:
        entries = [entry for entry in entries if _is_loaded(entry)][:1]
        if not entries:
            raise _validation_error(
                "account_not_loaded", "No IBA account is currently loaded."
            )
    if not entries:
        raise _validation_error(
            "account_not_found", "No IBA account matches the supplied selectors."
        )
    if len(entries) != 1:
        key = "account_ambiguous" if has_target else "account_required"
        raise _validation_error(key, "Select one unambiguous IBA account.")
    entry = entries[0]
    if not _is_loaded(entry):
        raise _validation_error(
            "account_not_loaded", "The selected IBA account is not loaded."
        )
    return entry


async def _async_check_write_permission(
    hass: HomeAssistant, call: ServiceCall, entry: TunnelflightConfigEntry
) -> None:
    """Require user control of this account; preserve trusted automation calls."""
    if (user_id := call.context.user_id) is None:
        return
    user = await hass.auth.async_get_user(user_id)
    if user is None:
        raise UnknownUser(
            context=call.context,
            config_entry_id=entry.entry_id,
            permission=POLICY_CONTROL,
        )
    if user.is_admin:
        return
    registry = er.async_get(hass)
    if any(
        user.permissions.check_entity(entity.entity_id, POLICY_CONTROL)
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id)
    ):
        return
    raise Unauthorized(
        context=call.context,
        config_entry_id=entry.entry_id,
        perm_category=CAT_ENTITIES,
        permission=POLICY_CONTROL,
    )


async def _async_api_call[T](
    hass: HomeAssistant, entry: TunnelflightConfigEntry, operation: Awaitable[T]
) -> T:
    """Surface typed API failures without copying upstream text into HA errors."""
    try:
        return await operation
    except AuthenticationError:
        entry.async_start_reauth(hass)
        key = "action_auth_failed"
        message = "Sign in to the selected IBA account again."
    except WriteOutcomeUnknown:
        key = "write_outcome_unknown"
        message = (
            "The flight-time submission could not be confirmed. "
            "Check your IBA logbook before submitting the same flight again."
        )
    except CannotConnect:
        key = "action_cannot_connect"
        message = "Unable to connect to IBA. Try again later."
    except InvalidResponse:
        key = "action_invalid_response"
        message = "IBA returned an invalid or unsuccessful response."
    except TunnelflightError:
        key = "action_failed"
        message = "The IBA action could not be completed."
    raise HomeAssistantError(
        message, translation_domain=DOMAIN, translation_key=key
    ) from None


async def _async_refresh_entry(
    entry: TunnelflightConfigEntry,
) -> tuple[bool, list[str]]:
    """Distinguish a complete refresh, unavailable sections and a failed poll."""
    if not _is_loaded(entry):
        return False, []
    coordinator = entry.runtime_data
    try:
        await coordinator.async_refresh()
    except HomeAssistantError, TunnelflightError:
        return False, []
    if (
        not _is_loaded(entry)
        or entry.runtime_data is not coordinator
        or not coordinator.last_update_success
    ):
        return False, []
    unavailable = unavailable_sections(coordinator.data)
    return not unavailable, unavailable


@callback
def _respond(
    hass: HomeAssistant,
    call: ServiceCall,
    result: ServiceResponse,
    title: str,
    message: str,
) -> ServiceResponse | None:
    """Return automation data or preserve notifications for existing callers."""
    if call.return_response:
        return result
    persistent_notification.async_create(hass, message, title)
    return None


async def _async_log_flight_time(
    hass: HomeAssistant, call: ServiceCall
) -> ServiceResponse | None:
    """Submit once to the selected account and refresh only after confirmation."""
    entry = _select_entry(hass, call.data)
    await _async_check_write_permission(hass, call, entry)
    # The auth lookup may yield while the selected account is being unloaded.
    entry = _select_entry(hass, {CONF_CONFIG_ENTRY_ID: entry.entry_id})
    entry_date: datetime = call.data.get("entry_date", dt_util.utcnow())
    if entry_date.tzinfo is None:
        entry_date = entry_date.replace(
            tzinfo=dt_util.get_time_zone(hass.config.time_zone)
        )
    await _async_api_call(
        hass,
        entry,
        entry.runtime_data.api.log_flight_time(
            call.data["tunnel_id"],
            call.data["time"],
            call.data.get("comment", ""),
            dt_util.as_utc(entry_date),
        ),
    )
    refreshed, unavailable = await _async_refresh_entry(entry)
    message = f"Saved {call.data['time']} minutes to the selected IBA logbook."
    if unavailable:
        message += (
            " The flight was saved and profile data refreshed, but some skills "
            "data is unavailable. Do not submit the same flight again."
        )
    elif not refreshed:
        message += (
            " The flight was saved, but the account data could not be refreshed. "
            "Do not submit the same flight again; refresh the account data later."
        )
    result: JsonObjectType = {
        "success": True,
        "refreshed": refreshed,
        "config_entry_id": entry.entry_id,
    }
    if unavailable:
        result["unavailable_sections"] = [*unavailable]
    return _respond(
        hass,
        call,
        result,
        "IBA flight time saved",
        message,
    )


def _cell(value: Any) -> str:
    """Keep catalog text in a single readable notification-table cell."""
    return escape(" ".join(str(value or "").split())).replace("|", "\\|")


async def _async_find_tunnels(
    hass: HomeAssistant, call: ServiceCall
) -> ServiceResponse | None:
    """Search the shared catalog through an available account's existing client."""
    entry = _select_entry(hass, call.data, catalog=True)
    tunnels = await _async_api_call(hass, entry, entry.runtime_data.api.get_tunnels())
    term = call.data.get("search_term", "").strip().casefold()
    country = call.data.get("country", "").strip().casefold()
    results: list[JsonObjectType] = []
    for tunnel_id, tunnel in tunnels.items():
        title = str(tunnel.get("title") or "")
        city = str(tunnel.get("address_city") or "")
        location = str(tunnel.get("country") or "")
        if term and term not in title.casefold() and term not in city.casefold():
            continue
        if country and country not in location.casefold():
            continue
        results.append(
            {"id": tunnel_id, "title": title, "country": location, "city": city}
        )
    results.sort(key=lambda item: (str(item["title"]).casefold(), int(str(item["id"]))))
    rows = ["| ID | Tunnel | City | Country |", "|---|---|---|---|"]
    rows.extend(
        "| "
        + " | ".join(_cell(item[key]) for key in ("id", "title", "city", "country"))
        + " |"
        for item in results[:20]
    )
    if len(results) > 20:
        rows.append(
            f"\nShowing 20 of {len(results)} matches. Refine the search for fewer results."
        )
    message = "\n".join(rows) if results else "No matching tunnels were found."
    return _respond(
        hass,
        call,
        {"tunnels": [*results], "count": len(results)},
        f"IBA tunnels: {len(results)} matches",
        message,
    )


async def _async_list_countries(
    hass: HomeAssistant, call: ServiceCall
) -> ServiceResponse | None:
    """List countries in the current shared tunnel catalog."""
    entry = _select_entry(hass, call.data, catalog=True)
    tunnels = await _async_api_call(hass, entry, entry.runtime_data.api.get_tunnels())
    countries = sorted(
        {
            str(tunnel["country"])
            for tunnel in tunnels.values()
            if tunnel.get("country")
        },
        key=str.casefold,
    )
    return _respond(
        hass,
        call,
        {"countries": [*countries], "count": len(countries)},
        f"IBA tunnel countries: {len(countries)}",
        "\n".join(f"- {_cell(country)}" for country in countries)
        or "No tunnel countries were returned.",
    )


async def _async_refresh_data(
    hass: HomeAssistant, call: ServiceCall
) -> ServiceResponse | None:
    """Refresh a selected account or all accounts, reporting partial failures."""
    if CONF_CONFIG_ENTRY_ID in call.data or CONF_USERNAME in call.data:
        entries = [_select_entry(hass, call.data)]
    else:
        entries = _entries(hass)
    if not entries:
        raise _validation_error("no_accounts", "Configure an IBA account first.")
    results = []
    for entry in entries:
        success, unavailable = await _async_refresh_entry(entry)
        result: JsonObjectType = {
            "config_entry_id": entry.entry_id,
            "success": success,
        }
        if unavailable:
            result["unavailable_sections"] = [*unavailable]
        results.append(result)
    refreshed = sum(bool(result["success"]) for result in results)
    failed = len(results) - refreshed
    incomplete = sum("unavailable_sections" in result for result in results)
    if failed > incomplete and not call.return_response:
        raise HomeAssistantError(
            f"Fully refreshed {refreshed} IBA account(s); {failed} account(s) had incomplete or failed refreshes.",
            translation_domain=DOMAIN,
            translation_key="refresh_failed",
            translation_placeholders={
                "refreshed": str(refreshed),
                "failed": str(failed),
            },
        )
    message = f"Refreshed {refreshed} IBA account(s)."
    if incomplete:
        message += (
            f" {incomplete} account(s) refreshed profile data, but skills require "
            "membership payment."
        )
    return _respond(
        hass,
        call,
        {
            "success": failed == 0,
            "refreshed": refreshed,
            "failed": failed,
            "accounts": [*results],
        },
        "IBA data refreshed",
        message,
    )


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register actions once, independently of whether any account is loaded."""
    for service, handler, schema in (
        (SERVICE_LOG_TIME, _async_log_flight_time, SERVICE_LOG_TIME_SCHEMA),
        (SERVICE_FIND_TUNNELS, _async_find_tunnels, SERVICE_FIND_TUNNELS_SCHEMA),
        (SERVICE_LIST_COUNTRIES, _async_list_countries, SERVICE_ACCOUNT_SCHEMA),
        (SERVICE_REFRESH_DATA, _async_refresh_data, SERVICE_ACCOUNT_SCHEMA),
    ):
        if not hass.services.has_service(DOMAIN, service):
            hass.services.async_register(
                DOMAIN,
                service,
                partial(handler, hass),
                schema=schema,
                supports_response=SupportsResponse.OPTIONAL,
            )
