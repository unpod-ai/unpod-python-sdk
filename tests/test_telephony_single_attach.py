"""``client.telephony.attach(numbers, type=...)`` and ``client.telephony.detach(numbers)``.

One attach and one detach for every kind of number. The old methods keep working and warn.
Fixtures use the real wire shape (``{"status_code", "message", "data"}``); nothing talks to a server.
"""

from __future__ import annotations

import pytest

from unpod.agents import AgentNumbersResource
from unpod.management.numbers import NumbersResource as SpeechNumbersResource
from unpod.telephony import (
    ATTACH_TYPES,
    AgentAttachResult,
    AgentDetachResult,
    TelephonyNamespace,
)

ATTACH = "/telephony/numbers/attach/"
DETACH = "/telephony/numbers/detach/"
NUM = "+918069760249"


def _env(data):
    return {"status_code": 200, "message": "Success", "data": data}


ATTACHED = _env(
    {
        "agent_id": None,
        "numbers": [
            {
                "number_id": 269,
                "number": NUM,
                "connection_state": "NOT_LINKED",
                "agent_id": "paradise",
                "kind": "pipeline",
                "application_id": None,
                "ok": True,
            }
        ],
    }
)
DETACHED = _env({"numbers": [{"number_id": 269, "number": NUM, "ok": True}]})


class _FakeHTTP:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def post(self, path, json=None):
        self.calls.append(("POST", path, json))
        return DETACHED if path == DETACH else ATTACHED

    async def put(self, path, json=None):
        self.calls.append(("PUT", path, json))
        return _env({"number_id": "1", "number": NUM})

    async def delete_with_response(self, path):
        self.calls.append(("DELETE", path, None))
        return _env({"number_id": "1", "number": NUM})


def _ns():
    http = _FakeHTTP()
    return TelephonyNamespace(http), http


def _body(http):
    assert len(http.calls) == 1, http.calls
    verb, path, body = http.calls[0]
    assert (verb, path) == ("POST", ATTACH)
    return body


# ── what each type sends ─────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_a_supervoice_agent_is_sent_as_a_pipeline_with_its_agent_id():
    ns, http = _ns()
    res = await ns.attach(NUM, "agent", agent_id="paradise")
    assert isinstance(res, AgentAttachResult)
    assert _body(http) == {
        "numbers": [NUM],
        "attach_type": "pipeline",
        "supervoice_agent_id": "paradise",
    }
    item = res.numbers[0]
    assert (item.ok, item.kind, item.agent_id) == (True, "pipeline", "paradise")


@pytest.mark.anyio
async def test_a_dashboard_pilot_is_sent_as_an_agent_with_agent_id():
    ns, http = _ns()
    await ns.attach(NUM, "pilot", agent_id="sales")
    assert _body(http) == {
        "numbers": [NUM],
        "attach_type": "agent",
        "agent_id": "sales",
    }


@pytest.mark.anyio
async def test_the_backend_name_pipeline_is_accepted_as_a_supervoice_agent():
    ns, http = _ns()
    await ns.attach(NUM, "pipeline", agent_id="paradise")
    assert _body(http)["attach_type"] == "pipeline"
    assert _body_has(http, "supervoice_agent_id", "paradise")


def _body_has(http, key, value):
    return http.calls[0][2].get(key) == value


@pytest.mark.anyio
async def test_an_application_is_sent_with_its_id():
    ns, http = _ns()
    await ns.attach(NUM, "application", application_id=12)
    assert _body(http) == {
        "numbers": [NUM],
        "attach_type": "application",
        "application_id": 12,
    }


@pytest.mark.anyio
async def test_a_human_call_number_sends_no_target():
    ns, http = _ns()
    await ns.attach(NUM, "human_call")
    assert _body(http) == {"numbers": [NUM], "attach_type": "human_call"}


@pytest.mark.anyio
async def test_many_numbers_go_in_one_request_and_a_bare_string_is_one_number():
    ns, http = _ns()
    await ns.attach([NUM, "+910000000001"], "agent", agent_id="a")
    assert http.calls[0][2]["numbers"] == [NUM, "+910000000001"]
    ns, http = _ns()
    await ns.attach(NUM, "agent", agent_id="a")
    assert http.calls[0][2]["numbers"] == [NUM]  # never split into characters


@pytest.mark.anyio
async def test_optional_fields_are_sent_only_when_given():
    ns, http = _ns()
    await ns.attach(
        NUM,
        "agent",
        agent_id="a",
        channels_count=3,
        product_id="unpod.dev",
        bridge_slug="b-1",
        region="IN",
    )
    body = _body(http)
    assert (
        body["channels_count"],
        body["product_id"],
        body["bridge_slug"],
        body["region"],
    ) == (
        3,
        "unpod.dev",
        "b-1",
        "IN",
    )
    ns, http = _ns()
    await ns.attach(NUM, "agent", agent_id="a")
    assert not {"channels_count", "product_id", "bridge_slug", "region"} & set(
        http.calls[0][2]
    )


@pytest.mark.anyio
async def test_the_agent_id_is_trimmed():
    ns, http = _ns()
    await ns.attach(NUM, "agent", agent_id="  paradise ")
    assert _body(http)["supervoice_agent_id"] == "paradise"


# ── mistakes raise before any request ────────────────────────────────────────


@pytest.mark.anyio
@pytest.mark.parametrize(
    "type_,kwargs",
    [
        ("nonsense", {}),
        (None, {}),
        ("agent", {}),  # no agent_id
        ("agent", {"agent_id": "  "}),
        ("pilot", {}),
        ("agent", {"agent_id": "a", "application_id": 12}),
        ("application", {}),  # no application_id
        ("application", {"application_id": 12, "agent_id": "a"}),
        ("human_call", {"agent_id": "a"}),
        ("human_call", {"application_id": 12}),
        ("agent", {"agent_id": "a", "channels_count": 0}),
    ],
)
async def test_a_bad_request_is_refused_before_any_http(type_, kwargs):
    ns, http = _ns()
    with pytest.raises(ValueError):
        await ns.attach(NUM, type_, **kwargs)
    assert http.calls == []


@pytest.mark.anyio
@pytest.mark.parametrize("numbers", [[], "", ["+91", " "], [None]])
async def test_empty_or_blank_numbers_are_refused(numbers):
    ns, http = _ns()
    with pytest.raises(ValueError):
        await ns.attach(numbers, "human_call")
    with pytest.raises(ValueError):
        await ns.detach(numbers)
    assert http.calls == []


def test_the_type_table_is_what_the_docs_promise():
    assert ATTACH_TYPES == {
        "agent": "pipeline",
        "pilot": "agent",
        "application": "application",
        "human_call": "human_call",
        "pipeline": "pipeline",
    }


# ── detach ───────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_detach_posts_the_numbers_to_the_detach_route():
    ns, http = _ns()
    res = await ns.detach([NUM, "+910000000001"])
    assert isinstance(res, AgentDetachResult)
    assert http.calls == [("POST", DETACH, {"numbers": [NUM, "+910000000001"]})]
    ns, http = _ns()
    await ns.detach(NUM)
    assert http.calls[0][2] == {"numbers": [NUM]}


# ── the old methods still work and now warn ──────────────────────────────────


@pytest.mark.anyio
async def test_telephony_numbers_attach_still_works_unchanged_and_warns():
    ns, http = _ns()
    with pytest.warns(DeprecationWarning, match=r"client\.telephony\.attach"):
        await ns.numbers.attach(NUM, agent_id="sales")
    # its agent_id is still a dashboard agent, exactly as before
    assert _body(http) == {"numbers": [NUM], "agent_id": "sales"}


@pytest.mark.anyio
async def test_telephony_numbers_detach_still_works_and_warns():
    ns, http = _ns()
    with pytest.warns(DeprecationWarning, match=r"client\.telephony\.detach"):
        await ns.numbers.detach(NUM)
    assert http.calls == [("POST", DETACH, {"numbers": [NUM]})]


@pytest.mark.anyio
async def test_client_numbers_attach_and_detach_still_work_and_warn():
    http = _FakeHTTP()
    http.post = _speech_post(
        http
    )  # the speech route answers one number, not a result list
    res = SpeechNumbersResource(http)
    with pytest.warns(DeprecationWarning, match=r"client\.telephony\.attach"):
        await res.attach("n-1", "paradise", number=NUM)
    with pytest.warns(DeprecationWarning, match=r"client\.telephony\.detach"):
        await res.detach("n-1")
    assert [c[:2] for c in http.calls] == [
        ("POST", "/api/v2/platform/speech/v1/numbers/n-1/attach"),
        ("DELETE", "/api/v2/platform/speech/v1/numbers/n-1/attach"),
    ]


@pytest.mark.anyio
async def test_agents_numbers_attach_and_detach_still_work_and_warn():
    http = _FakeHTTP()
    http.post = _speech_post(http)
    res = AgentNumbersResource(http)
    with pytest.warns(DeprecationWarning, match=r"client\.telephony\.attach"):
        await res.attach("paradise", NUM)
    with pytest.warns(DeprecationWarning, match=r"client\.telephony\.detach"):
        await res.detach("n-1")
    assert [c[:2] for c in http.calls] == [
        ("POST", f"/api/v2/platform/speech/v1/numbers/{NUM}/attach"),
        ("DELETE", "/api/v2/platform/speech/v1/numbers/n-1/attach"),
    ]


def _speech_post(http):
    async def post(path, json=None):
        http.calls.append(("POST", path, json))
        return _env(
            {"number_id": "n-1", "id": "n-1", "number": NUM, "status": "assigned"}
        )

    return post


# ── the new methods never warn ───────────────────────────────────────────────


@pytest.mark.anyio
async def test_the_new_methods_do_not_warn():
    import warnings

    ns, _ = _ns()
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        await ns.attach(NUM, "human_call")
        await ns.detach(NUM)


def test_the_blocking_client_exposes_attach_and_detach():
    from unpod.client import _SyncTelephonyNamespace

    ns, _ = _ns()
    sync = _SyncTelephonyNamespace(ns)
    assert callable(sync.attach) and callable(sync.detach)
