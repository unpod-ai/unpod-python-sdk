"""``client.telephony.calls.create``: one way to start a call, as an agent call or a raw leg.

An agent call (``agent_id=`` or ``pipe_id=``) goes to the speech route and returns a ``Call``. A raw
leg (neither) goes to the SBC call API and returns a ``TelephonyCall``. Mixing the two raises before
any request. Nothing here talks to a server.
"""

from __future__ import annotations

import warnings

import httpx
import pytest

from unpod.management.calls import CallsResource as ManagementCalls
from unpod.models import Call
from unpod.telephony import (
    CALL_API_PATHS,
    TelephonyAPIError,
    TelephonyCall,
    TelephonyNamespace,
)
from unpod.telephony.calls import _AGENT_CALLS

LEG_PATH = CALL_API_PATHS["create_call"]
FROM, TO = "+918069760249", "+918847348129"


def _env(data):
    return {"status_code": 200, "message": "Success", "data": data}


AGENT_CALL = _env(
    {
        "id": "SCL_abc123",
        "status": "pending",
        "agent_id": "paradise",
        "from_number": FROM,
        "to_number": TO,
    }
)
LEG_CALL = _env(
    {"call_id": "k@c", "state": "initiated", "direction": "outbound", "legs": []}
)


class _FakeHTTP:
    """Records (verb, path, json, headers); answers by path; can raise a canned error."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple] = []

    async def post(self, path, json=None, headers=None):
        self.calls.append(("POST", path, json, headers))
        if self.error:
            raise self.error
        return LEG_CALL if path == LEG_PATH else AGENT_CALL


def _ns(error=None):
    http = _FakeHTTP(error)
    return TelephonyNamespace(http), http


def _status_error(status, body):
    request = httpx.Request("POST", "https://h.example/x")
    return httpx.HTTPStatusError(
        "boom",
        request=request,
        response=httpx.Response(status, json=body, request=request),
    )


# ── an agent call ────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_an_agent_call_goes_to_the_speech_route_and_returns_a_call():
    ns, http = _ns()
    call = await ns.calls.create(
        FROM, TO, agent_id="paradise", instructions="be brief", data={"name": "Asha"}
    )
    assert isinstance(call, Call)
    assert (call.call_id, call.status, call.agent_id) == (
        "SCL_abc123",
        "pending",
        "paradise",
    )
    assert http.calls == [
        (
            "POST",
            _AGENT_CALLS,
            {
                "to_number": TO,
                "from_number": FROM,
                "agent_id": "paradise",
                "instructions": "be brief",
                "data": {"name": "Asha"},
            },
            None,
        )
    ]


@pytest.mark.anyio
async def test_the_caller_id_is_optional_for_an_agent_call():
    ns, http = _ns()
    await ns.calls.create(to=TO, agent_id="paradise")
    body = http.calls[0][2]
    assert body == {"to_number": TO, "agent_id": "paradise"}
    assert "from_number" not in body


@pytest.mark.anyio
async def test_a_pipe_id_also_makes_an_agent_call():
    ns, http = _ns()
    await ns.calls.create(FROM, TO, pipe_id="PIPE_1")
    assert http.calls[0][1] == _AGENT_CALLS
    assert http.calls[0][2]["pipe_id"] == "PIPE_1"


@pytest.mark.anyio
async def test_an_agent_call_sends_nothing_it_was_not_given():
    ns, http = _ns()
    await ns.calls.create(FROM, TO, agent_id="paradise")
    assert set(http.calls[0][2]) == {"to_number", "from_number", "agent_id"}


# ── a raw leg is unchanged ───────────────────────────────────────────────────


@pytest.mark.anyio
async def test_a_raw_leg_still_goes_to_the_sbc_call_api_and_returns_a_telephony_call():
    ns, http = _ns()
    call = await ns.calls.create(
        FROM,
        TO,
        answer_url="https://example.com/answer",
        record=True,
        idempotency_key="k-1",
    )
    assert isinstance(call, TelephonyCall)
    assert (call.call_id, call.state) == ("k@c", "initiated")
    verb, path, body, headers = http.calls[0]
    assert (verb, path) == ("POST", LEG_PATH)
    assert body["from"] == FROM and body["to"] == TO
    assert body["answer_url"] == "https://example.com/answer" and body["record"] is True
    assert headers and headers.get("Idempotency-Key") == "k-1"


@pytest.mark.anyio
async def test_a_bare_from_and_to_is_still_a_raw_leg():
    ns, http = _ns()
    call = await ns.calls.create(FROM, TO)
    assert isinstance(call, TelephonyCall)
    assert http.calls[0][1] == LEG_PATH


# ── an explicit type decides the path ────────────────────────────────────────


@pytest.mark.anyio
async def test_type_agent_goes_through_the_agent_path():
    ns, http = _ns()
    call = await ns.calls.create(FROM, TO, type="agent", agent_id="paradise")
    assert isinstance(call, Call)
    assert http.calls[0][1] == _AGENT_CALLS


@pytest.mark.anyio
async def test_type_human_goes_through_the_sbc_path():
    ns, http = _ns()
    call = await ns.calls.create(
        FROM, TO, type="human", answer_url="https://example.com/a"
    )
    assert isinstance(call, TelephonyCall)
    assert http.calls[0][1] == LEG_PATH
    assert http.calls[0][2]["answer_url"] == "https://example.com/a"


@pytest.mark.anyio
async def test_human_call_is_accepted_as_another_name_for_human():
    ns, http = _ns()
    await ns.calls.create(FROM, TO, type="human_call")
    assert http.calls[0][1] == LEG_PATH


@pytest.mark.anyio
async def test_the_type_is_case_and_space_insensitive():
    ns, http = _ns()
    await ns.calls.create(FROM, TO, type=" Agent ", agent_id="paradise")
    assert http.calls[0][1] == _AGENT_CALLS


@pytest.mark.anyio
async def test_pipe_id_works_with_type_agent():
    ns, http = _ns()
    await ns.calls.create(FROM, TO, type="agent", pipe_id="PIPE_1")
    assert http.calls[0][2]["pipe_id"] == "PIPE_1"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"type": "nonsense"},
        {"type": 5},
        {"type": "agent"},  # no agent id
        {"type": "agent", "agent_id": "  "},
        {"type": "human", "agent_id": "paradise"},  # a human call has no agent
        {"type": "human", "pipe_id": "PIPE_1"},
        {"type": "human", "instructions": "x"},
        {"type": "human", "data": {"k": 1}},
        {"type": "agent", "agent_id": "a", "answer_url": "https://example.com/a"},
    ],
)
async def test_a_type_that_contradicts_the_arguments_is_refused_before_any_request(
    kwargs,
):
    ns, http = _ns()
    with pytest.raises(ValueError):
        await ns.calls.create(FROM, TO, **kwargs)
    assert http.calls == []


@pytest.mark.anyio
async def test_leaving_type_out_still_infers_it_so_old_callers_are_unchanged():
    ns, http = _ns()
    await ns.calls.create(FROM, TO, agent_id="paradise")
    await ns.calls.create(FROM, TO)
    assert [c[1] for c in http.calls] == [_AGENT_CALLS, LEG_PATH]


# ── mixing the two shapes raises before any request ──────────────────────────


@pytest.mark.anyio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"agent_id": "a", "answer_url": "https://example.com/a"},
        {"agent_id": "a", "record": False},  # False is still a leg option
        {"pipe_id": "p", "idempotency_key": "k"},
        {"agent_id": "a", "ring_timeout": 30},
        {"agent_id": "a", "metadata": {"k": "v"}},
        {"instructions": "x"},  # agent options with no agent
        {"data": {"k": 1}},
    ],
)
async def test_mixing_agent_and_leg_options_is_refused(kwargs):
    ns, http = _ns()
    with pytest.raises(ValueError):
        await ns.calls.create(FROM, TO, **kwargs)
    assert http.calls == []


@pytest.mark.anyio
async def test_the_error_names_the_options_that_do_not_belong():
    ns, _ = _ns()
    with pytest.raises(ValueError) as info:
        await ns.calls.create(
            FROM, TO, agent_id="a", answer_url="https://example.com/a", record=True
        )
    message = str(info.value)
    assert "answer_url" in message and "record" in message
    assert "ring_timeout" not in message  # only what was actually passed


@pytest.mark.anyio
@pytest.mark.parametrize(
    "args,kwargs",
    [
        ((FROM, None), {}),  # no destination
        ((FROM, ""), {"agent_id": "a"}),
        ((None, TO), {}),  # a raw leg needs a caller id
        ((), {}),
    ],
)
async def test_to_is_always_required_and_a_raw_leg_needs_from(args, kwargs):
    ns, http = _ns()
    with pytest.raises(ValueError):
        await ns.calls.create(*args, **kwargs)
    assert http.calls == []


# ── errors ───────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_an_agent_call_refused_by_the_server_raises_a_telephony_api_error_with_a_code():
    ns, _ = _ns(
        _status_error(400, {"detail": "agent_not_found", "message": "No such agent."})
    )
    with pytest.raises(TelephonyAPIError) as info:
        await ns.calls.create(FROM, TO, agent_id="ghost")
    assert (info.value.status_code, info.value.code) == (400, "agent_not_found")


@pytest.mark.anyio
async def test_a_raw_leg_refused_by_the_server_still_raises_the_same_error_type():
    ns, _ = _ns(
        _status_error(400, {"error": "from not owned", "code": "from_not_owned"})
    )
    with pytest.raises(TelephonyAPIError) as info:
        await ns.calls.create(FROM, TO)
    assert info.value.code == "from_not_owned"


# ── the old method ───────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_client_calls_create_still_works_unchanged_and_warns():
    http = _FakeHTTP()
    http.post = _management_post(http)
    with pytest.warns(DeprecationWarning, match=r"client\.telephony\.calls\.create"):
        call = await ManagementCalls(http).create(
            to_number=TO, from_number=FROM, agent_id="paradise"
        )
    assert isinstance(call, Call)
    assert http.calls == [
        (
            "POST",
            _AGENT_CALLS,
            {"to_number": TO, "agent_id": "paradise", "from_number": FROM},
            None,
        )
    ]


def _management_post(http):
    async def post(path, json=None, headers=None):
        http.calls.append(("POST", path, json, headers))
        return AGENT_CALL

    return post


@pytest.mark.anyio
async def test_the_new_method_does_not_warn():
    ns, _ = _ns()
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        await ns.calls.create(FROM, TO, agent_id="paradise")
        await ns.calls.create(FROM, TO)


# ── the route resolves from the host root ────────────────────────────────────


def test_the_agent_route_is_addressed_from_the_host_root():
    from unpod.management._auth import TokenAuth
    from unpod.management._http import AsyncHTTPClient

    base = "https://h.example/api/v2/platform"
    http = AsyncHTTPClient(auth=TokenAuth(token="t", org_handle="acme"), base_url=base)
    client = httpx.AsyncClient(base_url=base)
    url = client.build_request("POST", http._url(_AGENT_CALLS)).url
    assert str(url) == "https://h.example/api/v2/platform/speech/v1/calls"


def test_the_blocking_client_reaches_the_same_method():
    from unpod.client import _SyncTelephonyNamespace

    ns, _ = _ns()
    assert callable(_SyncTelephonyNamespace(ns).calls.create)
