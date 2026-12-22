"""Asynchronous IBA API client with isolated, verified account authentication."""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import monotonic
from typing import Any

import aiohttp
from yarl import URL

BASE_URL = "https://api.tunnelflight.com"
LOGIN_PATH = "/api/auth/login"
PROFILE_PATH = "/api/account/profile/user"
TUNNELS_PATH = "/api/account/logbook/tunnels/"
LOG_TIME_PATH = "/api/account/logbook/member/time/"
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15, connect=5)
OPERATION_TIMEOUT = 45
MAX_RESPONSE_BYTES = 1024 * 1024
WRITE_UNKNOWN_MESSAGE = (
    "The flight entry could not be confirmed; check the IBA logbook before trying again"
)


class TunnelflightError(Exception):
    """Base error containing a safe, user-facing explanation only."""


class AuthenticationError(TunnelflightError):
    """Authentication failed or the authenticated account changed."""


class CannotConnect(TunnelflightError):
    """The provider is temporarily unavailable."""


class InvalidResponse(TunnelflightError):
    """The response does not satisfy the endpoint's expected contract."""


class _PaymentRequired(InvalidResponse):
    """The provider returned its explicit membership payment restriction."""


class WriteOutcomeUnknown(TunnelflightError):
    """A submitted flight entry could not be confirmed; do not replay it."""


class _SessionExpired(AuthenticationError):
    """A read received HTTP 401 and may refresh authentication once."""


@dataclass(frozen=True, slots=True)
class _Response:
    """Keep response metadata without exposing credentials in its repr."""

    status: int
    data: Any = field(repr=False)
    headers: Mapping[str, str] = field(repr=False)


def _identifier(value: Any) -> str | None:
    """Return the canonical numeric ID accepted by IBA's path parameters."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    value = str(value).strip()
    if re.fullmatch(r"[0-9]{1,20}", value) and int(value) > 0:
        return str(int(value))
    return None


def _has_error(data: Mapping[str, Any]) -> bool:
    """Recognize explicit failure flags without inspecting free-text messages."""
    success = data.get("success")
    status = data.get("status")
    return (
        success is False
        or ("success" in data and success == 0)
        or (isinstance(success, str) and success.lower() == "false")
        or bool(data.get("error"))
        or bool(data.get("errors"))
        or (
            isinstance(status, str)
            and status.lower() in ("error", "failed", "failure", "unauthorized")
        )
    )


def _object(data: Any, endpoint: str) -> dict[str, Any]:
    """Validate an object without including its potentially private contents."""
    if not isinstance(data, dict) or _has_error(data):
        raise InvalidResponse(f"IBA returned an invalid {endpoint} response")
    return data


def _timestamp(value: Any) -> float | None:
    """Parse a finite epoch value or timezone-aware ISO datetime."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, str) and "T" in value:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                return None
            number = parsed.timestamp()
        else:
            number = float(value)
        if not math.isfinite(number):
            return None
        datetime.fromtimestamp(number, UTC)
        return number
    except OverflowError, OSError, TypeError, ValueError:
        return None


def _date(value: Any) -> str | None:
    """Normalize dates in UTC, without depending on the host timezone."""
    if isinstance(value, str):
        try:
            return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
        except ValueError:
            pass
    timestamp = _timestamp(value)
    return (
        datetime.fromtimestamp(timestamp, UTC).date().isoformat()
        if timestamp is not None
        else None
    )


def _skill_level(value: Any) -> int | None:
    """Keep a missing or unknown skill distinct from a genuine zero level."""
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if normalized in ("yes", "no"):
        return int(normalized == "yes")
    if match := re.fullmatch(r"level\s+([0-9]{1,3})", normalized):
        return int(match[1])
    return None


def _pending(value: Any) -> bool | None:
    """Parse the provider's boolean flags without treating text as truthy."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    return None


def unavailable_sections(data: Mapping[str, Any] | None) -> list[str]:
    """Identify explicitly unavailable optional sections of a verified snapshot."""
    if data is None:
        return []
    return [
        section
        for section in ("skills_levels", "logbook_skills")
        if data.get(f"{section}_available") is False
    ]


def _normalize_data(
    profile: dict[str, Any],
    skills: dict[str, Any] | None,
    logbook: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Build a verified snapshot without treating missing sections as empty results."""
    data = dict(profile)
    data["skills_levels_available"] = skills is not None
    data["logbook_skills_available"] = logbook is not None
    skills = skills or {}
    payment = profile.get("paymentData")
    payment = payment if isinstance(payment, dict) else {}
    status = payment.get("paymentStatus", profile.get("payment_status"))
    data["payment_status"] = status.lower() if isinstance(status, str) else None
    data["payment_expiry_date"] = _date(payment.get("nextDate"))
    data["currency_renewal_date"] = _date(profile.get("currency_renewal_date_flyer"))
    data["last_flight"] = _timestamp(profile.get("last_flight"))

    flight_time = profile.get("total_flight_time")
    match = (
        re.fullmatch(r"([0-9]{1,8}):([0-5]?[0-9])", flight_time)
        if isinstance(flight_time, str)
        else None
    )
    hours, minutes = (int(part) for part in match.groups()) if match else (None, None)
    data["total_flight_time"] = f"{hours}:{minutes:02d}" if match else None
    data["total_flight_time_hours"] = hours
    data["total_flight_time_minutes"] = minutes
    data["total_flight_time_total_minutes"] = (
        hours * 60 + minutes if hours is not None and minutes is not None else None
    )

    data["level1"] = skills.get("level1")
    data["level1_pending"] = _pending(skills.get("level1Pending"))
    for discipline in ("static", "dynamic", "formation"):
        raw = skills.get(discipline)
        level = _skill_level(raw)
        pending = _pending(skills.get(f"{discipline}Pending"))
        data[discipline] = raw if isinstance(raw, str) else None
        data[f"{discipline}_level"] = level
        data[f"{discipline}_pending"] = pending
        status = None
        if pending:
            status = "pending"
        elif level is not None:
            status = "passed" if level > 0 else "not_passed"
        data[f"{discipline}_level_status"] = status

    categories: dict[str, list[dict[str, Any]]] = {}
    for item in logbook or []:
        category = item.get("cat_name")
        name = item.get("skill_name")
        status = item.get("status")
        if (
            _has_error(item)
            or not isinstance(category, str)
            or not all(
                isinstance(value, str) and value for value in (category, name, status)
            )
        ):
            raise InvalidResponse("IBA returned an invalid logbook skill")
        categories.setdefault(category, []).append(
            {
                "id": item.get("id"),
                "name": name,
                "status": status,
                "entry_date": _timestamp(item.get("entry_date")),
                "approval_date": _timestamp(item.get("approval_date")),
                "instructor": item.get("instructor_name"),
            }
        )
    data["logbook_entries"] = logbook
    data["skills_by_category"] = categories if logbook is not None else None
    return data


class TunnelflightApi:
    """Use a caller-owned, account-isolated session for all IBA operations.

    The caller must give each account its own ClientSession/cookie jar and must
    release that session at the end of the config entry or validation flow.
    """

    def __init__(
        self,
        username: str,
        password: str,
        session: aiohttp.ClientSession,
        expected_member_id: str | None = None,
    ) -> None:
        """Initialize one account without creating an unowned HTTP session."""
        self._username = username.strip().lower()
        self._password = password
        self._session = session
        self._member_id = _identifier(expected_member_id)
        if expected_member_id is not None and self._member_id is None:
            raise InvalidResponse("The configured IBA member ID is invalid")
        self._token: str | None = None
        self._authenticated = False
        self._auth_generation = 0
        self._auth_lock = asyncio.Lock()
        self._retry_not_before = 0.0

    @property
    def member_id(self) -> str | None:
        """Return the verified member identity, or the expected identity before login."""
        return self._member_id

    @asynccontextmanager
    async def _operation(self) -> AsyncIterator[None]:
        """Bound the complete read/login operation, including authentication waits."""
        try:
            async with asyncio.timeout(OPERATION_TIMEOUT):
                yield
        except TimeoutError:
            raise CannotConnect(
                "IBA did not respond within the operation timeout"
            ) from None

    def _clear_authentication(self) -> None:
        """Discard only this account's authentication state."""
        self._authenticated = False
        self._token = None
        self._session.cookie_jar.clear()

    def _check_identity(self, value: Any) -> str:
        """Pin the member ID and reject account changes before returning data."""
        member_id = _identifier(value)
        if member_id is None:
            raise InvalidResponse("IBA did not return a valid member identity")
        if self._member_id is not None and self._member_id != member_id:
            self._clear_authentication()
            raise AuthenticationError(
                "The authenticated IBA account does not match the configured account"
            )
        self._member_id = member_id
        return member_id

    def _profile(self, data: Any) -> dict[str, Any]:
        """Validate a profile before accepting account data or submitting a write."""
        profile = _object(data, "profile")
        self._check_identity(profile.get("member_id"))
        return profile

    @staticmethod
    def _token_from_response(response: _Response) -> str | None:
        """Support the observed top-level, nested and header token variants."""
        data = response.data if isinstance(response.data, dict) else {}
        nested = data.get("data")
        nested = nested if isinstance(nested, dict) else {}
        candidates: tuple[object, ...] = (
            data.get("token"),
            data.get("access_token"),
            nested.get("token"),
            nested.get("access_token"),
            response.headers.get("token"),
        )
        authorization = response.headers.get("Authorization", "")
        if authorization.lower().startswith("bearer "):
            candidates += (authorization.split(" ", 1)[1],)
        for token in candidates:
            if (
                isinstance(token, str)
                and 0 < len(token) <= 8192
                and not any(char in token for char in "\r\n")
            ):
                return token
        return None

    async def _authenticate(
        self, failed_generation: int | None = None
    ) -> dict[str, Any] | None:
        """Serialize logins and return a profile only when a login was required."""
        async with self._auth_lock:
            if self._authenticated and failed_generation != self._auth_generation:
                return None
            self._clear_authentication()
            try:
                response = await self._request(
                    "POST",
                    LOGIN_PATH,
                    payload={
                        "username": self._username,
                        "password": self._password,
                        "passcode": "",
                        "enable2fa": False,
                        "checkTwoFactor": True,
                        "passcodeOption": "email",
                    },
                    login=True,
                )
                if isinstance(response.data, dict):
                    if _has_error(response.data):
                        raise AuthenticationError("IBA rejected the login credentials")
                    if response.data.get("member_id") is not None:
                        self._check_identity(response.data["member_id"])
                self._token = self._token_from_response(response)
                if self._token is None and not self._session.cookie_jar.filter_cookies(
                    URL(BASE_URL + PROFILE_PATH)
                ):
                    raise AuthenticationError(
                        "IBA did not establish an authenticated session"
                    )
                # A protected profile, not a success message or a dummy token,
                # establishes authentication for both token and cookie logins.
                profile = self._profile((await self._request("GET", PROFILE_PATH)).data)
                self._authenticated = True
                self._auth_generation += 1
                return profile
            except TunnelflightError:
                self._clear_authentication()
                raise

    async def login(self) -> bool:
        """Verify authentication, raising a typed error if login cannot complete."""
        async with self._operation():
            await self._authenticate()
        return True

    async def _get(self, path: str) -> Any:
        """Read an endpoint with at most one reauthentication after HTTP 401."""
        profile = await self._authenticate()
        if path == PROFILE_PATH and profile is not None:
            return profile
        for attempt in range(2):
            generation = self._auth_generation
            try:
                return (await self._request("GET", path)).data
            except _SessionExpired:
                if attempt:
                    if generation == self._auth_generation:
                        self._clear_authentication()
                    raise AuthenticationError(
                        "IBA authentication expired after retry"
                    ) from None
                profile = await self._authenticate(generation)
                if path == PROFILE_PATH and profile is not None:
                    return profile
        raise AuthenticationError("IBA authentication could not be established")

    def _set_rate_limit(self, value: str | None) -> None:
        """Honor a valid Retry-After without sleeping inside an HA action."""
        delay = 60.0
        if value:
            try:
                delay = float(value)
            except ValueError:
                try:
                    until = parsedate_to_datetime(value)
                    if until.tzinfo is not None:
                        delay = (until - datetime.now(UTC)).total_seconds()
                except TypeError, ValueError, OverflowError:
                    pass
        if not math.isfinite(delay):
            delay = 60.0
        self._retry_not_before = monotonic() + max(0.0, delay)

    def _check_status(
        self, status: int, headers: Mapping[str, str], *, login: bool, write: bool
    ) -> None:
        """Classify HTTP failures without leaking response bodies or headers."""
        if status == 429:
            self._set_rate_limit(headers.get("Retry-After"))
            raise CannotConnect("IBA is rate limited; try again later")
        if login and status in (400, 401, 403):
            raise AuthenticationError("IBA rejected the login credentials")
        if status == 401:
            raise _SessionExpired("IBA authentication has expired")
        if status == 403:
            raise AuthenticationError("IBA denied access to this account")
        if write and (status >= 500 or status == 202 or 300 <= status < 400):
            raise WriteOutcomeUnknown(WRITE_UNKNOWN_MESSAGE)
        if status >= 500:
            raise CannotConnect("The IBA service is temporarily unavailable")
        if status not in (200, 201) and not (login and status == 202):
            raise InvalidResponse(f"IBA returned an unexpected HTTP status ({status})")

    @staticmethod
    async def _read_json(response: aiohttp.ClientResponse, *, login: bool) -> Any:
        """Read a bounded JSON body; login may be verified through cookies alone."""
        body = bytearray()
        async for chunk in response.content.iter_chunked(65536):
            body.extend(chunk)
            if len(body) > MAX_RESPONSE_BYTES:
                raise InvalidResponse("The IBA response exceeded the size limit")
        content_type = (
            response.headers.get("Content-Type", "").partition(";")[0].lower()
        )
        if content_type != "application/json" and not content_type.endswith("+json"):
            if login:
                return None
            raise InvalidResponse("IBA returned a non-JSON response")
        try:
            return json.loads(body)
        except ValueError, RecursionError:
            if login:
                return None
            raise InvalidResponse("IBA returned invalid JSON") from None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        login: bool = False,
        write: bool = False,
    ) -> _Response:
        """Perform one request; never redirect credentials or retry a write here."""
        if monotonic() < self._retry_not_before:
            raise CannotConnect("IBA is rate limited; try again later")
        headers = {
            "Accept": "application/json",
            "User-Agent": "HomeAssistant-IBA-Tunnelflight",
        }
        if self._token and not login:
            headers["token"] = self._token
        try:
            async with self._session.request(
                method,
                BASE_URL + path,
                json=payload,
                headers=headers,
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
            ) as response:
                if method == "GET" and response.status == 422:
                    data = await self._read_json(response, login=False)
                    if (
                        isinstance(data, dict)
                        and data.get("message") == "Payment required"
                    ):
                        raise _PaymentRequired("IBA membership payment required")
                self._check_status(
                    response.status, response.headers, login=login, write=write
                )
                data = await self._read_json(response, login=login)
                return _Response(response.status, data, response.headers.copy())
        except aiohttp.ClientError, TimeoutError:
            if write:
                raise WriteOutcomeUnknown(WRITE_UNKNOWN_MESSAGE) from None
            raise CannotConnect("Unable to communicate with IBA") from None
        except InvalidResponse:
            if write:
                raise WriteOutcomeUnknown(WRITE_UNKNOWN_MESSAGE) from None
            raise

    async def get_user_data(self) -> dict[str, Any]:
        """Keep verified profile data when optional skills require membership payment."""
        async with self._operation():
            profile = self._profile(await self._get(PROFILE_PATH))
            member_id = self.member_id
            try:
                skills = _object(
                    await self._get(
                        f"/api/account/dashboard/flyer-skills-levels/{member_id}"
                    ),
                    "skills",
                )
                if skills and not skills.keys() & {
                    "level1",
                    "static",
                    "dynamic",
                    "formation",
                    "level1Pending",
                    "staticPending",
                    "dynamicPending",
                    "formationPending",
                }:
                    raise InvalidResponse(
                        "IBA returned an unrecognized skills response"
                    )
            except _PaymentRequired:
                skills = None

            try:
                logbook = await self._get(
                    f"/api/account/logbook/skills/open-suspended-not_current/{member_id}"
                )
                if not isinstance(logbook, list) or not all(
                    isinstance(item, dict) for item in logbook
                ):
                    raise InvalidResponse("IBA returned an invalid logbook response")
            except _PaymentRequired:
                logbook = None
            return _normalize_data(profile, skills, logbook)

    async def get_tunnels(self) -> dict[int, dict[str, Any]]:
        """Return validated tunnel IDs and display fields."""
        async with self._operation():
            data = await self._get(TUNNELS_PATH)
            if not isinstance(data, list):
                raise InvalidResponse("IBA returned an invalid tunnels response")
            tunnels = {}
            for item in data:
                if (
                    not isinstance(item, dict)
                    or (identifier := _identifier(item.get("entry_id"))) is None
                ):
                    raise InvalidResponse("IBA returned an invalid tunnel")
                if not isinstance(item.get("title"), str) or not item["title"]:
                    raise InvalidResponse("IBA returned an invalid tunnel name")
                if int(identifier) in tunnels:
                    raise InvalidResponse("IBA returned duplicate tunnel IDs")
                tunnels[int(identifier)] = {
                    key: item.get(key) if isinstance(item.get(key), str) else ""
                    for key in (
                        "title",
                        "country",
                        "size",
                        "manufacturer",
                        "address",
                        "address_city",
                        "status",
                    )
                }
            return tunnels

    @staticmethod
    def _confirm_write(data: Any) -> dict[str, Any]:
        """Accept explicit success or a created entry identity, never text guesses.

        Message-only and other undocumented variants need a sanitized provider
        fixture before they can safely be treated as confirmation.
        """
        if isinstance(data, dict) and _has_error(data):
            raise InvalidResponse("IBA rejected the flight entry")
        if isinstance(data, dict) and (
            data.get("success") is True
            or data.get("status") in ("success", "ok")
            or _identifier(data.get("entry_id")) is not None
        ):
            return data
        raise WriteOutcomeUnknown(WRITE_UNKNOWN_MESSAGE)

    async def log_flight_time(
        self,
        tunnel_id: int,
        time_minutes: int,
        comment: str = "",
        entry_date: datetime | int | float | None = None,
    ) -> dict[str, Any]:
        """Submit a flight entry once, after verifying the account and target tunnel."""
        if (
            isinstance(tunnel_id, bool)
            or not isinstance(tunnel_id, int)
            or tunnel_id < 1
        ):
            raise InvalidResponse("A positive tunnel ID is required")
        if (
            isinstance(time_minutes, bool)
            or not isinstance(time_minutes, int)
            or not 1 <= time_minutes <= 120
        ):
            raise InvalidResponse("Flight time must be between 1 and 120 whole minutes")
        if not isinstance(comment, str):
            raise InvalidResponse("The flight comment must be text")
        timestamp: float | None
        if entry_date is None:
            timestamp = datetime.now(UTC).timestamp()
        elif isinstance(entry_date, datetime):
            if entry_date.tzinfo is None:
                raise InvalidResponse("The flight date must include a timezone")
            timestamp = _timestamp(entry_date.timestamp())
        else:
            timestamp = _timestamp(entry_date)
        if timestamp is None:
            raise InvalidResponse("The flight date is invalid")

        submitted = False
        try:
            async with asyncio.timeout(OPERATION_TIMEOUT):
                self._profile(await self._get(PROFILE_PATH))
                tunnels = await self.get_tunnels()
                if tunnel_id not in tunnels:
                    raise InvalidResponse(
                        "The selected tunnel is not present in the IBA catalogue"
                    )
                payload = {
                    "entry_id": "",
                    "status": "open",
                    "entry_date": int(timestamp),
                    "tunnel": str(tunnel_id),
                    "tunnel_name": tunnels[tunnel_id]["title"],
                    "comment": comment,
                    "time": str(time_minutes),
                }
                submitted = True
                response = await self._request(
                    "POST", LOG_TIME_PATH, payload=payload, write=True
                )
                return self._confirm_write(response.data)
        except TimeoutError:
            if submitted:
                raise WriteOutcomeUnknown(WRITE_UNKNOWN_MESSAGE) from None
            raise CannotConnect(
                "IBA did not respond within the operation timeout"
            ) from None
