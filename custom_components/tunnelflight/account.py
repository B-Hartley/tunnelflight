"""Account identity and isolated HTTP sessions."""

from aiohttp import ClientSession
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession


def normalize_username(username: str) -> str:
    """Use the same account spelling for lookup and authentication."""
    return username.strip().lower()


def create_account_session(
    hass: HomeAssistant, *, auto_cleanup: bool = True
) -> ClientSession:
    """Create an isolated cookie jar, sharing only HA's managed transport.

    HA detaches entry sessions on unload or shutdown. Short-lived flows disable
    automatic cleanup and detach immediately when done. Never close the shared
    connector: that would interrupt other integrations.
    """
    return async_create_clientsession(hass, auto_cleanup=auto_cleanup)
