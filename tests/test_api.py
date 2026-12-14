"""Offline API regressions using synthetic accounts and local HTTP servers."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from pytest_socket import socket_allow_hosts

from custom_components.tunnelflight import api as api_module
from custom_components.tunnelflight.api import (
    LOG_TIME_PATH,
    LOGIN_PATH,
    PROFILE_PATH,
    TUNNELS_PATH,
    AuthenticationError,
    CannotConnect,
    InvalidResponse,
    TunnelflightApi,
    WriteOutcomeUnknown,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.enable_socket]


@pytest.fixture(autouse=True)
def allow_loopback_connections_only(socket_enabled):
    """Permit local test servers while blocking accidental external requests."""
    socket_allow_hosts(["127.0.0.1", "::1"], allow_unix_socket=True)


SKILLS_PATH = "/api/account/dashboard/flyer-skills-levels/123"
LOGBOOK_PATH = "/api/account/logbook/skills/open-suspended-not_current/123"
Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def reply(
    data: Any = None,
    *,
    status: int = 200,
    headers: dict[str, str] | None = None,
    text: str | None = None,
) -> Handler:
    """Build a fresh response for each local request."""

    async def handle(_request: web.Request) -> web.Response:
        if text is not None:
            return web.Response(text=text, status=status, headers=headers)
        return web.json_response(data, status=status, headers=headers)

    return handle


class LocalIba:
    """A small local provider with deliberately observable cookie precedence."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.overrides: dict[tuple[str, str], Handler] = {}
        self.cookie_login = False

    def calls(self, path: str) -> list[dict[str, Any]]:
        return [request for request in self.requests if request["path"] == path]

    async def handle(self, request: web.Request) -> web.StreamResponse:
        payload = await request.json() if request.can_read_body else None
        account = request.cookies.get("session") or request.headers.get(
            "token", ""
        ).removeprefix("token-")
        self.requests.append(
            {
                "path": request.path,
                "method": request.method,
                "headers": dict(request.headers),
                "payload": payload,
                "account": account,
            }
        )
        if handler := self.overrides.get((request.method, request.path)):
            return await handler(request)
        if request.path == LOGIN_PATH:
            username = payload["username"]
            if self.cookie_login:
                response = web.json_response({"success": True})
                response.set_cookie("session", username)
                return response
            return web.json_response({"token": f"token-{username}"})
        if account not in ("alice", "bob"):
            return web.json_response({"error": "unauthorized"}, status=401)
        member_id = "123" if account == "alice" else "456"
        if request.path == PROFILE_PATH:
            return web.json_response(
                {
                    "member_id": member_id,
                    "screen_name": account,
                    "paymentData": {"paymentStatus": "Active", "nextDate": 1798761600},
                    "currency_flyer": 1,
                    "currency_renewal_date_flyer": 1798761600,
                    "total_flight_time": "3:34",
                    "last_flight": "2026-01-02T01:00:00+02:00",
                }
            )
        if request.path.startswith("/api/account/dashboard/flyer-skills-levels/"):
            return web.json_response(
                {
                    "level1": "Yes",
                    "static": "Yes",
                    "dynamic": "No",
                    "formation": "Level 2",
                }
            )
        if request.path.startswith("/api/account/logbook/skills/"):
            return web.json_response([])
        if request.path == TUNNELS_PATH:
            return web.json_response(
                [{"entry_id": "248", "title": "Synthetic tunnel", "country": "UK"}]
            )
        if request.path == LOG_TIME_PATH:
            return web.json_response({"success": True})
        return web.Response(status=404)


@pytest.fixture
async def iba(aiohttp_server, monkeypatch):
    """Route every API request to a local test server, never to IBA."""
    provider = LocalIba()
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", provider.handle)
    server = await aiohttp_server(app)
    monkeypatch.setattr(api_module, "BASE_URL", str(server.make_url("")))
    return provider


@pytest.fixture
async def make_api(iba):
    """Give every synthetic account an explicitly owned, isolated session."""
    sessions = []

    def create(username="alice", *, expected_member_id=None):
        session = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        sessions.append(session)
        return TunnelflightApi(
            username, "synthetic-password", session, expected_member_id
        )

    yield create
    for session in sessions:
        await session.close()


@pytest.mark.parametrize(
    ("data", "headers"),
    [
        ({"token": "token-alice"}, {}),
        ({"access_token": "token-alice"}, {}),
        ({"data": {"token": "token-alice"}}, {}),
        ({"data": {"access_token": "token-alice"}}, {}),
        ({}, {"Token": "token-alice"}),
        ({}, {"authorization": "Bearer token-alice"}),
    ],
)
async def test_token_variants_require_a_verified_profile(iba, make_api, data, headers):
    iba.overrides[("POST", LOGIN_PATH)] = reply(data, headers=headers)
    api = make_api(" Alice ")

    assert await api.login() is True
    assert api.member_id == "123"
    assert iba.calls(LOGIN_PATH)[0]["payload"]["username"] == "alice"
    assert len(iba.calls(PROFILE_PATH)) == 1
    assert iba.calls(PROFILE_PATH)[0]["headers"]["token"] == "token-alice"
    assert "Cookie" not in iba.calls(PROFILE_PATH)[0]["headers"]


@pytest.mark.parametrize("body", ["json", "html", "invalid_json"])
async def test_cookie_only_login_is_verified_without_a_dummy_token(iba, make_api, body):
    async def login(_request):
        if body == "json":
            response = web.json_response({"success": True})
        else:
            response = web.Response(
                text="<html>Signed in</html>",
                content_type="application/json"
                if body == "invalid_json"
                else "text/html",
            )
        response.set_cookie("session", "alice")
        return response

    iba.overrides[("POST", LOGIN_PATH)] = login
    api = make_api()
    assert await api.login()
    assert api.member_id == "123"
    assert iba.calls(PROFILE_PATH)[0]["headers"]["Cookie"] == "session=alice"
    assert "token" not in iba.calls(PROFILE_PATH)[0]["headers"]


@pytest.mark.parametrize(
    "data",
    [
        {"success": True},
        {"success": False},
        {"error": "wrong password"},
        {"token": "bad\r\nheader"},
        {"token": 123},
        {"data": []},
    ],
)
async def test_login_does_not_accept_an_unverified_success_message(iba, make_api, data):
    iba.overrides[("POST", LOGIN_PATH)] = reply(data)
    with pytest.raises(AuthenticationError):
        await make_api().login()
    assert not iba.calls(PROFILE_PATH)


async def test_two_cookie_accounts_remain_isolated_during_reads_and_writes(
    iba, make_api
):
    iba.cookie_login = True
    alice, bob = make_api("alice"), make_api("bob")
    for api, member_id in ((alice, "123"), (bob, "456"), (alice, "123"), (bob, "456")):
        assert (await api.get_user_data())["member_id"] == member_id
        assert await api.log_flight_time(248, 3) == {"success": True}
    assert [call["account"] for call in iba.calls(LOG_TIME_PATH)] == [
        "alice",
        "bob",
        "alice",
        "bob",
    ]
    assert all("token" not in call["headers"] for call in iba.requests)


async def test_concurrent_reads_share_one_login(iba, make_api):
    api = make_api()
    snapshots = await asyncio.gather(*(api.get_user_data() for _ in range(6)))
    assert all(snapshot["member_id"] == "123" for snapshot in snapshots)
    assert len(iba.calls(LOGIN_PATH)) == 1


async def test_profile_is_read_once_per_refresh_and_legacy_fields_are_preserved(
    iba, make_api
):
    iba.overrides[("GET", LOGBOOK_PATH)] = reply(
        [
            {
                "id": 9,
                "cat_name": "Static",
                "skill_name": "Stable flight",
                "status": "open",
                "approval_date": "2026-01-01T23:00:00Z",
                "instructor_name": "Synthetic instructor",
            }
        ]
    )
    data = await make_api().get_user_data()
    assert len(iba.calls(PROFILE_PATH)) == 1
    assert data["payment_status"] == "active"
    assert data["payment_expiry_date"] == "2027-01-01"
    assert data["currency_renewal_date"] == "2027-01-01"
    assert data["last_flight"] == datetime(2026, 1, 1, 23, tzinfo=UTC).timestamp()
    assert data["total_flight_time"] == "3:34"
    assert data["total_flight_time_hours"] == 3
    assert data["total_flight_time_minutes"] == 34
    assert data["total_flight_time_total_minutes"] == 214
    assert data["static_level"] == 1
    assert data["dynamic_level"] == 0
    assert data["dynamic_level_status"] == "not_passed"
    assert data["formation_level"] == 2
    skill = data["skills_by_category"]["Static"][0]
    assert skill["name"] == "Stable flight"
    assert skill["approval_date"] == datetime(2026, 1, 1, 23, tzinfo=UTC).timestamp()
    assert skill["instructor"] == "Synthetic instructor"


async def test_missing_fields_remain_unknown_and_level_one_does_not_promote_disciplines(
    iba, make_api
):
    iba.overrides[("GET", PROFILE_PATH)] = reply(
        {"member_id": "123", "paymentData": None}
    )
    iba.overrides[("GET", SKILLS_PATH)] = reply(
        {"level1": "Yes", "dynamic": "No", "formation": "unknown"}
    )
    data = await make_api().get_user_data()
    for field in (
        "payment_status",
        "payment_expiry_date",
        "currency_renewal_date",
        "last_flight",
        "total_flight_time",
        "total_flight_time_total_minutes",
        "static_level",
        "static_level_status",
        "formation_level",
    ):
        assert data[field] is None
    assert data["dynamic_level"] == 0
    assert data["dynamic_level_status"] == "not_passed"
    assert data["skills_by_category"] == {}


@pytest.mark.parametrize(
    "member_id", [None, True, 0, -1, [], {}, "../other", "123/456", "abc", "123.0"]
)
async def test_invalid_member_identity_is_rejected_before_member_endpoints(
    iba, make_api, member_id
):
    iba.overrides[("GET", PROFILE_PATH)] = reply({"member_id": member_id})
    with pytest.raises(InvalidResponse):
        await make_api().get_user_data()
    assert not iba.calls(SKILLS_PATH)


async def test_expected_member_identity_and_changed_identity_fail_closed(iba, make_api):
    with pytest.raises(AuthenticationError):
        await make_api(expected_member_id="456").login()
    api = make_api(expected_member_id="123")
    await api.login()
    iba.overrides[("GET", PROFILE_PATH)] = reply({"member_id": "456"})
    with pytest.raises(AuthenticationError):
        await api.log_flight_time(248, 2)
    assert not iba.calls(LOG_TIME_PATH)


async def test_login_member_claim_must_match_the_verified_profile(iba, make_api):
    iba.overrides[("POST", LOGIN_PATH)] = reply(
        {"token": "token-alice", "member_id": "456"}
    )
    with pytest.raises(AuthenticationError, match="does not match"):
        await make_api().get_user_data()
    assert not iba.calls(SKILLS_PATH)


async def test_invalid_configured_member_id_fails_before_network_use(iba, make_api):
    with pytest.raises(InvalidResponse, match="configured IBA member ID"):
        make_api(expected_member_id="../bad-id")
    assert not iba.requests


@pytest.mark.parametrize("path", [PROFILE_PATH, SKILLS_PATH])
async def test_one_expired_read_authenticates_again_and_recovers(iba, make_api, path):
    api = make_api()
    await api.login()

    async def expired_once(_request):
        del iba.overrides[("GET", path)]
        return web.Response(status=401)

    iba.overrides[("GET", path)] = expired_once
    assert (await api.get_user_data())["member_id"] == "123"
    assert len(iba.calls(LOGIN_PATH)) == 2


async def test_pending_flags_and_invalid_optional_dates_preserve_unknowns(
    iba, make_api
):
    iba.overrides[("GET", PROFILE_PATH)] = reply(
        {
            "member_id": "123",
            "last_flight": "2026-01-01T00:00:00",
            "currency_renewal_date_flyer": "not a date",
            "paymentData": {"nextDate": "2027-01-01"},
            "total_flight_time": "3:80",
        }
    )
    iba.overrides[("GET", SKILLS_PATH)] = reply(
        {
            "static": "Yes",
            "staticPending": True,
            "dynamic": "No",
            "dynamicPending": 1,
            "formation": "Yes",
            "formationPending": 0,
        }
    )
    data = await make_api().get_user_data()
    assert data["static_level_status"] == data["dynamic_level_status"] == "pending"
    assert data["formation_level_status"] == "passed"
    assert data["payment_expiry_date"] == "2027-01-01"
    assert data["last_flight"] is None
    assert data["currency_renewal_date"] is None
    assert data["total_flight_time"] is None


@pytest.mark.parametrize("phase", ["login", "read", "write"])
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_credential_requests_never_follow_redirects(
    iba, make_api, aiohttp_server, phase, status
):
    received = []

    async def capture(request):
        received.append(request.path)
        return web.json_response({"success": True})

    destination = web.Application()
    destination.router.add_route("*", "/{path:.*}", capture)
    server = await aiohttp_server(destination)
    api = make_api()
    if phase != "login":
        await api.login()
    method, path = {
        "login": ("POST", LOGIN_PATH),
        "read": ("GET", PROFILE_PATH),
        "write": ("POST", LOG_TIME_PATH),
    }[phase]
    iba.overrides[(method, path)] = reply(
        status=status, headers={"Location": str(server.make_url("/capture"))}
    )
    with pytest.raises(WriteOutcomeUnknown if phase == "write" else InvalidResponse):
        if phase == "login":
            await api.login()
        elif phase == "read":
            await api.get_user_data()
        else:
            await api.log_flight_time(248, 2)
    assert received == []


@pytest.mark.parametrize(
    ("status", "error", "attempts", "logins"),
    [
        (401, AuthenticationError, 2, 2),
        (403, AuthenticationError, 1, 1),
        (304, InvalidResponse, 1, 1),
        (500, CannotConnect, 1, 1),
    ],
)
async def test_failed_reads_have_bounded_retries(
    iba, make_api, status, error, attempts, logins
):
    iba.overrides[("GET", SKILLS_PATH)] = reply({}, status=status)
    with pytest.raises(error):
        await make_api().get_user_data()
    assert len(iba.calls(SKILLS_PATH)) == attempts
    assert len(iba.calls(LOGIN_PATH)) == logins
    assert all("If-None-Match" not in call["headers"] for call in iba.requests)


async def test_rate_limit_honors_retry_after_without_repeated_requests(
    iba, make_api, monkeypatch
):
    now = 100.0
    monkeypatch.setattr(api_module, "monotonic", lambda: now)
    iba.overrides[("GET", SKILLS_PATH)] = reply(
        {}, status=429, headers={"Retry-After": "30"}
    )
    api = make_api()
    for _ in range(2):
        with pytest.raises(CannotConnect, match="rate limited"):
            await api.get_user_data()
    assert len(iba.calls(SKILLS_PATH)) == 1
    now += 31
    del iba.overrides[("GET", SKILLS_PATH)]
    assert (await api.get_user_data())["member_id"] == "123"


@pytest.mark.parametrize(
    "retry_after",
    [
        "not a date",
        "NaN",
        "inf",
        format_datetime(datetime.now(UTC) + timedelta(hours=1), usegmt=True),
    ],
)
async def test_invalid_or_date_retry_after_remains_bounded(iba, make_api, retry_after):
    iba.overrides[("GET", PROFILE_PATH)] = reply(
        {}, status=429, headers={"Retry-After": retry_after}
    )
    api = make_api()
    for _ in range(2):
        with pytest.raises(CannotConnect):
            await api.login()
    assert len(iba.calls(LOGIN_PATH)) == 1
    assert len(iba.calls(PROFILE_PATH)) == 1


@pytest.mark.parametrize(
    ("path", "data"),
    [
        (PROFILE_PATH, []),
        (PROFILE_PATH, {"member_id": "123", "error": "failed"}),
        (SKILLS_PATH, []),
        (SKILLS_PATH, {"error": "failed"}),
        (SKILLS_PATH, {"message": "invalid login"}),
        (LOGBOOK_PATH, {}),
        (LOGBOOK_PATH, [None]),
        (LOGBOOK_PATH, [{"cat_name": "Static"}]),
    ],
)
async def test_invalid_provider_shapes_fail_the_refresh(iba, make_api, path, data):
    iba.overrides[("GET", path)] = reply(data)
    with pytest.raises(InvalidResponse):
        await make_api().get_user_data()


@pytest.mark.parametrize("body", ["<html>Login required</html>", "{not-json", ""])
async def test_non_json_or_invalid_json_reads_fail_without_retry(iba, make_api, body):
    iba.overrides[("GET", SKILLS_PATH)] = reply(
        text=body,
        headers={
            "Content-Type": "application/json" if body.startswith("{") else "text/html"
        },
    )
    with pytest.raises(InvalidResponse):
        await make_api().get_user_data()
    assert len(iba.calls(SKILLS_PATH)) == 1


@pytest.mark.parametrize(
    "body",
    ["[" * 2000 + "]" * 2000, '{"member_id":' + "9" * 5000 + "}"],
    ids=["deep_nesting", "huge_integer"],
)
async def test_json_parser_limits_produce_safe_typed_errors(iba, make_api, body):
    iba.overrides[("GET", PROFILE_PATH)] = reply(
        text=body, headers={"Content-Type": "application/json"}
    )
    with pytest.raises(InvalidResponse, match="invalid"):
        await make_api().login()
    assert len(iba.calls(PROFILE_PATH)) == 1


async def test_response_size_is_bounded(iba, make_api, monkeypatch):
    monkeypatch.setattr(api_module, "MAX_RESPONSE_BYTES", 64)
    iba.overrides[("GET", PROFILE_PATH)] = reply(
        {"member_id": "123", "private": "x" * 100}
    )
    with pytest.raises(InvalidResponse, match="size limit"):
        await make_api().login()


@pytest.mark.parametrize(
    "data",
    [{"success": True}, {"status": "success"}, {"status": "ok"}, {"entry_id": "789"}],
)
async def test_writes_accept_explicit_confirmation_and_preserve_payload(
    iba, make_api, data
):
    iba.overrides[("POST", LOG_TIME_PATH)] = reply(data, status=201)
    result = await make_api().log_flight_time(
        248, 5, "Synthetic private comment", datetime(2026, 1, 1, tzinfo=UTC)
    )
    assert result == data
    assert iba.calls(LOG_TIME_PATH)[0]["payload"] == {
        "entry_id": "",
        "status": "open",
        "entry_date": 1767225600,
        "tunnel": "248",
        "tunnel_name": "Synthetic tunnel",
        "comment": "Synthetic private comment",
        "time": "5",
    }


@pytest.mark.parametrize(
    "data",
    [
        {"success": False},
        {"success": "false"},
        {"error": "rejected"},
        {"status": "failed"},
        {"success": True, "errors": ["rejected"]},
    ],
)
async def test_rejected_writes_never_report_success(iba, make_api, data):
    iba.overrides[("POST", LOG_TIME_PATH)] = reply(data)
    with pytest.raises(InvalidResponse, match="rejected"):
        await make_api().log_flight_time(248, 1)
    assert len(iba.calls(LOG_TIME_PATH)) == 1


@pytest.mark.parametrize(
    "data",
    [
        {},
        None,
        [],
        {"message": "not ok"},
        {"message": "success"},
        {"ok": True},
        {"success": "true"},
    ],
)
async def test_unrecognized_write_results_are_explicitly_uncertain(iba, make_api, data):
    iba.overrides[("POST", LOG_TIME_PATH)] = reply(data)
    with pytest.raises(WriteOutcomeUnknown, match="check the IBA logbook"):
        await make_api().log_flight_time(248, 1)
    assert len(iba.calls(LOG_TIME_PATH)) == 1


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, AuthenticationError),
        (403, AuthenticationError),
        (429, CannotConnect),
        (202, WriteOutcomeUnknown),
        (500, WriteOutcomeUnknown),
        (502, WriteOutcomeUnknown),
    ],
)
async def test_writes_are_never_blindly_retried(iba, make_api, status, error):
    iba.overrides[("POST", LOG_TIME_PATH)] = reply({"success": True}, status=status)
    with pytest.raises(error):
        await make_api().log_flight_time(248, 1)
    assert len(iba.calls(LOG_TIME_PATH)) == 1
    assert len(iba.calls(LOGIN_PATH)) == 1


async def test_text_containing_ok_is_not_write_confirmation(iba, make_api, caplog):
    secret = "synthetic-private-response-secret"
    iba.overrides[("POST", LOG_TIME_PATH)] = reply(text=f"not ok: {secret}")
    with pytest.raises(WriteOutcomeUnknown) as caught:
        await make_api().log_flight_time(248, 1, secret)
    assert secret not in str(caught.value)
    assert secret not in caplog.text
    assert "synthetic-password" not in caplog.text


async def test_connection_lost_after_submission_is_uncertain_and_not_replayed(
    iba, make_api
):
    async def disconnect(request):
        request.transport.close()
        return web.Response()

    iba.overrides[("POST", LOG_TIME_PATH)] = disconnect
    with pytest.raises(WriteOutcomeUnknown):
        await make_api().log_flight_time(248, 1)
    assert len(iba.calls(LOG_TIME_PATH)) == 1


@pytest.mark.parametrize(
    ("tunnel", "minutes", "date"),
    [
        (0, 1, None),
        (True, 1, None),
        (248, 0, None),
        (248, 121, None),
        (248, True, None),
        (248, 1.5, None),
        (248, 1, datetime(2026, 1, 1)),
        (248, 1, float("nan")),
    ],
)
async def test_bad_write_inputs_fail_before_any_network_request(
    iba, make_api, tunnel, minutes, date
):
    with pytest.raises(InvalidResponse):
        await make_api().log_flight_time(tunnel, minutes, entry_date=date)
    assert not iba.requests


@pytest.mark.parametrize(
    "data",
    [
        {"error": "failed"},
        [None],
        [{"entry_id": "bad", "title": "Synthetic"}],
        [{"entry_id": 248}],
        [{"entry_id": 248, "title": "One"}, {"entry_id": 248, "title": "Two"}],
        [],
    ],
)
async def test_invalid_catalogue_cannot_select_a_write_target(iba, make_api, data):
    iba.overrides[("GET", TUNNELS_PATH)] = reply(data)
    with pytest.raises(InvalidResponse):
        await make_api().log_flight_time(248, 1)
    assert not iba.calls(LOG_TIME_PATH)


async def test_operation_timeout_includes_authentication_lock_wait(
    iba, make_api, monkeypatch
):
    api = make_api()
    monkeypatch.setattr(api_module, "OPERATION_TIMEOUT", 0.01)
    async with api._auth_lock:
        with pytest.raises(CannotConnect, match="operation timeout"):
            await api.login()
    assert not iba.requests


@pytest.mark.parametrize("write", [False, True])
@pytest.mark.parametrize("timeout_kind", ["request", "operation"])
async def test_timeouts_are_bounded_and_writes_are_never_replayed(
    iba, make_api, monkeypatch, write, timeout_kind
):
    release = asyncio.Event()

    async def delayed(_request):
        await release.wait()
        return web.json_response({"success": True})

    api = make_api()
    await api.login()
    path = LOG_TIME_PATH if write else PROFILE_PATH
    iba.overrides[("POST" if write else "GET", path)] = delayed
    if timeout_kind == "request":
        monkeypatch.setattr(
            api_module, "REQUEST_TIMEOUT", aiohttp.ClientTimeout(total=0.02)
        )
    else:
        monkeypatch.setattr(api_module, "OPERATION_TIMEOUT", 0.02)
    try:
        with pytest.raises(WriteOutcomeUnknown if write else CannotConnect):
            if write:
                await api.log_flight_time(248, 1)
            else:
                await api.get_user_data()
    finally:
        release.set()
    assert len(iba.calls(LOG_TIME_PATH)) == int(write)


@pytest.mark.parametrize("write", [False, True])
async def test_cancellation_propagates_without_a_retry(iba, make_api, write):
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(_request):
        started.set()
        await release.wait()
        return web.json_response({"member_id": "123"})

    api = make_api()
    if write:
        await api.login()
    iba.overrides[
        ("POST" if write else "GET", LOG_TIME_PATH if write else PROFILE_PATH)
    ] = delayed
    task = asyncio.create_task(
        api.log_flight_time(248, 1) if write else api.get_user_data()
    )
    await started.wait()
    task.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
    assert len(iba.calls(LOGIN_PATH)) == 1
    assert len(iba.calls(PROFILE_PATH)) == (2 if write else 1)
    assert len(iba.calls(LOG_TIME_PATH)) == int(write)


@pytest.mark.parametrize(
    "unavailable", [(SKILLS_PATH,), (LOGBOOK_PATH,), (SKILLS_PATH, LOGBOOK_PATH)]
)
async def test_optional_422_preserves_profile_and_recovers(iba, make_api, unavailable):
    """Only the rejected skills section is unavailable, never a fabricated zero."""
    api = make_api()
    before = await api.get_user_data()
    assert before["dynamic_level"] == 0
    assert before["skills_by_category"] == {}
    for path in unavailable:
        iba.overrides[("GET", path)] = reply(
            {"message": "Payment required"}, status=422
        )
    data = await api.get_user_data()
    assert data["total_flight_time_total_minutes"] == 214
    assert data["payment_status"] == "active"
    assert data["skills_levels_available"] == (SKILLS_PATH not in unavailable)
    assert data["logbook_skills_available"] == (LOGBOOK_PATH not in unavailable)
    assert data["dynamic_level"] == (None if SKILLS_PATH in unavailable else 0)
    assert data["skills_by_category"] == (None if LOGBOOK_PATH in unavailable else {})
    assert data["logbook_entries"] == (None if LOGBOOK_PATH in unavailable else [])
    for path in unavailable:
        del iba.overrides[("GET", path)]
    assert await api.get_user_data() == before
    assert len(iba.calls(LOGIN_PATH)) == 1


async def test_profile_422_is_still_a_failure(iba, make_api):
    iba.overrides[("GET", PROFILE_PATH)] = reply(
        {"message": "Payment required"}, status=422
    )
    with pytest.raises(InvalidResponse):
        await make_api().get_user_data()
    assert not iba.calls(SKILLS_PATH)


async def test_optional_422_is_account_specific(iba, make_api):
    iba.overrides[("GET", SKILLS_PATH)] = reply(
        {"message": "Payment required"}, status=422
    )
    alice, bob = await asyncio.gather(
        make_api("alice").get_user_data(), make_api("bob").get_user_data()
    )
    assert alice["member_id"] == "123"
    assert bob["member_id"] == "456"
    assert alice["static_level"] is None
    assert bob["static_level"] == 1


async def test_write_422_is_not_confirmation(iba, make_api):
    iba.overrides[("POST", LOG_TIME_PATH)] = reply({"success": True}, status=422)
    with pytest.raises(WriteOutcomeUnknown):
        await make_api().log_flight_time(248, 1)
    assert len(iba.calls(LOG_TIME_PATH)) == 1


@pytest.mark.parametrize("path", [SKILLS_PATH, LOGBOOK_PATH])
@pytest.mark.parametrize(
    "body", [{}, {"message": "Invalid member"}, {"message": "payment required"}]
)
async def test_other_422_responses_fail_closed(iba, make_api, path, body):
    """Only the exact observed payment restriction is tolerated."""
    iba.overrides[("GET", path)] = reply(body, status=422)
    with pytest.raises(InvalidResponse):
        await make_api().get_user_data()


async def test_payment_required_write_is_not_confirmation(iba, make_api):
    iba.overrides[("POST", LOG_TIME_PATH)] = reply(
        {"message": "Payment required"}, status=422
    )
    with pytest.raises(WriteOutcomeUnknown):
        await make_api().log_flight_time(248, 1)
    assert len(iba.calls(LOG_TIME_PATH)) == 1
