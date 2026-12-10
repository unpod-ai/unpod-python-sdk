"""Tests for ``client.telephony.ivr_flows`` and ``ivr_flow`` on the inbound config.

Routes come from ``CALL_API_PATHS`` (unpod's SBC proxy, ``platform/sbc/v1/ivr-flows``);
the flow body is the builder's ``{"nodes": [...]}``.
"""

from __future__ import annotations

import httpx
import pytest

from unpod.telephony import (
    CALL_API_PATHS,
    InboundConfig,
    IvrFlow,
    IvrFlowAttachment,
    IvrFlowNode,
    TelephonyAPIError,
    TelephonyNamespace,
)


def _p(op: str, **kw: str) -> str:
    return CALL_API_PATHS[op].format(**kw)


def _env(data):
    return {"status_code": 200, "message": "ok", "data": data}


class _FakeHTTP:
    def __init__(
        self, responses: dict | None = None, error: Exception | None = None
    ) -> None:
        self.responses = responses or {}
        self.error = error
        self.calls: list[tuple] = []

    def _reply(self, method, path):
        if self.error:
            raise self.error
        return self.responses.get((method, path), {})

    async def get(self, path, params=None):
        self.calls.append(("GET", path, params))
        return self._reply("GET", path)

    async def post(self, path, json=None, headers=None, timeout=None):
        self.calls.append(("POST", path, json))
        return self._reply("POST", path)

    async def put(self, path, json=None):
        self.calls.append(("PUT", path, json))
        return self._reply("PUT", path)

    async def delete(self, path):
        self.calls.append(("DELETE", path, None))
        if self.error:
            raise self.error


NODES = [
    {"id": "s", "type": "start", "to": {"next": "m"}, "x": 10, "y": 20},
    {
        "id": "m",
        "type": "menu",
        "prompt": "Press 1 for sales.",
        "opts": [{"key": "1", "label": "Sales"}],
        "retries": 2,
        "timeout": 5,
        "to": {"1": "t", "timeout": "h"},
    },
    {"id": "t", "type": "transfer", "number": "+919811111111", "to": {}},
    {"id": "h", "type": "hangup", "prompt": "Bye.", "to": {}},
]

FLOW = {
    "id": 7,
    "name": "Support line",
    "timezone": "Asia/Kolkata",
    "flow": {"nodes": NODES},
    "sbc_id": "prod_org71_ivr_7",
    "created_at": "2026-12-10T10:00:00Z",
    "updated_at": "2026-12-10T10:00:00Z",
}


def test_ivr_flow_routes_are_on_the_sbc_proxy():
    assert _p("create_ivr_flow") == "/sbc/v1/ivr-flows"
    assert _p("list_ivr_flows") == "/sbc/v1/ivr-flows"
    for op in ("get_ivr_flow", "update_ivr_flow", "delete_ivr_flow"):
        assert _p(op, flow_id="7") == "/sbc/v1/ivr-flows/7"


@pytest.mark.anyio
async def test_create_list_get_update_delete():
    one = _p("get_ivr_flow", flow_id="7")
    http = _FakeHTTP(
        {
            ("POST", _p("create_ivr_flow")): _env(FLOW),
            ("GET", _p("list_ivr_flows")): _env([FLOW]),
            ("GET", one): _env(FLOW),
            ("PUT", one): _env({**FLOW, "name": "Renamed"}),
        }
    )
    flows = TelephonyNamespace(http).ivr_flows

    flow = await flows.create("Support line", {"nodes": NODES})
    assert http.calls[0] == (
        "POST",
        _p("create_ivr_flow"),
        {"name": "Support line", "timezone": "Asia/Kolkata", "flow": {"nodes": NODES}},
    )
    assert isinstance(flow, IvrFlow)
    assert flow.id == 7 and flow.sbc_id == "prod_org71_ivr_7"
    assert [n.type for n in flow.nodes] == ["start", "menu", "transfer", "hangup"]
    assert flow.nodes[1].to == {"1": "t", "timeout": "h"}
    assert flow.nodes[0].model_extra == {"x": 10, "y": 20}

    listed = await flows.list()
    assert [f.id for f in listed] == [7]

    got = await flows.get(7)
    assert http.calls[2][:2] == ("GET", one)
    assert got.timezone == "Asia/Kolkata"

    updated = await flows.update(7, name="Renamed")
    assert http.calls[3] == ("PUT", one, {"name": "Renamed"})
    assert updated.name == "Renamed"

    await flows.delete("7")
    assert http.calls[4] == ("DELETE", one, None)


@pytest.mark.anyio
async def test_flow_accepts_a_node_list_and_typed_nodes():
    http = _FakeHTTP({("POST", _p("create_ivr_flow")): _env(FLOW)})
    flows = TelephonyNamespace(http).ivr_flows
    await flows.create(
        "Night",
        [
            IvrFlowNode(id="s", type="start", to={"next": "h"}),
            {"id": "h", "type": "hangup", "prompt": "We are closed.", "to": {}},
        ],
        timezone="Europe/London",
    )
    assert http.calls[0][2] == {
        "name": "Night",
        "timezone": "Europe/London",
        "flow": {
            "nodes": [
                {"id": "s", "type": "start", "to": {"next": "h"}},
                {"id": "h", "type": "hangup", "prompt": "We are closed.", "to": {}},
            ]
        },
    }


@pytest.mark.anyio
async def test_update_sends_only_given_fields_and_needs_one():
    one = _p("update_ivr_flow", flow_id="7")
    http = _FakeHTTP({("PUT", one): _env(FLOW)})
    flows = TelephonyNamespace(http).ivr_flows
    await flows.update(7, flow={"nodes": NODES}, timezone="UTC")
    assert http.calls[0][2] == {"flow": {"nodes": NODES}, "timezone": "UTC"}
    with pytest.raises(ValueError):
        await flows.update(7)
    with pytest.raises(ValueError):
        await flows.create("bad", {"name": "no nodes"})
    assert len(http.calls) == 1


@pytest.mark.anyio
async def test_flow_in_use_maps_to_api_error():
    req = httpx.Request("DELETE", "https://x.test/sbc/v1/ivr-flows/7")
    resp = httpx.Response(
        409, request=req, json={"error": "flow is in use", "code": "conflict"}
    )
    http = _FakeHTTP(error=httpx.HTTPStatusError("409", request=req, response=resp))
    with pytest.raises(TelephonyAPIError) as exc:
        await TelephonyNamespace(http).ivr_flows.delete(7)
    assert exc.value.status_code == 409 and exc.value.code == "conflict"


@pytest.mark.anyio
async def test_inbound_ivr_flow_is_sent_and_exclusive_with_answer_url():
    http = _FakeHTTP(
        {("PUT", _p("set_did_inbound", number="%2B9180")): {"ivr_flow": 7}}
    )
    ns = TelephonyNamespace(http)
    cfg = await ns.inbound.set_did("+9180", {"ivr_flow": 7})
    assert http.calls[0][2] == {"ivr_flow": 7}
    assert cfg.ivr_flow == 7
    await ns.inbound.set_trunk("qa_trunk", InboundConfig(ivr_flow="7"))
    assert http.calls[1][:3] == (
        "PUT",
        _p("set_trunk_inbound", name="qa_trunk"),
        {"ivr_flow": "7"},
    )
    with pytest.raises(ValueError):
        await ns.inbound.set_did(
            "+9180", {"ivr_flow": 7, "answer_url": "https://a.test/answer"}
        )
    with pytest.raises(ValueError):
        await ns.inbound.set_trunk(
            "qa_trunk", InboundConfig(ivr_flow=7, answer_url="https://a.test/a")
        )
    assert len(http.calls) == 2


@pytest.mark.anyio
async def test_attach_and_detach_set_only_the_numbers_flow():
    path = _p("set_did_ivr_flow", number="%2B9180")
    assert path == "/sbc/v1/dids/%2B9180/ivr-flow"
    http = _FakeHTTP(
        {
            ("PUT", path): _env(
                {"number": "+9180", "ivr_flow": 7, "sync_state": "synced"}
            )
        }
    )
    flows = TelephonyNamespace(http).ivr_flows
    res = await flows.attach("+9180", 7)
    assert http.calls[0] == ("PUT", path, {"ivr_flow": 7})
    assert isinstance(res, IvrFlowAttachment)
    assert (res.number, res.ivr_flow, res.sync_state) == ("+9180", 7, "synced")

    http.responses[("PUT", path)] = _env(
        {"number": "+9180", "ivr_flow": None, "sync_state": "pending"}
    )
    res = await flows.detach("+9180")
    assert http.calls[1] == ("PUT", path, {"ivr_flow": None})
    assert res.ivr_flow is None and res.sync_state == "pending"


_ATTACH_ERRORS = [
    # An unknown flow, or another org's: the server's 400 bad_request.
    (
        400,
        {
            "detail": "bad_request",
            "message": "ivr_flow must be the id of one of the organization's IVR flows",
        },
        "bad_request",
    ),
    # 404 only for a number the org does not own.
    (404, {"detail": "not_found"}, "not_found"),
    # A number linked to a telephony application.
    (
        409,
        {"detail": "number_has_application", "message": "unlink it"},
        "number_has_application",
    ),
]


@pytest.mark.anyio
@pytest.mark.parametrize("status,body,code", _ATTACH_ERRORS)
async def test_attach_errors_map_to_api_error(status, body, code):
    req = httpx.Request("PUT", "https://x.test/sbc/v1/dids/%2B9180/ivr-flow")
    resp = httpx.Response(status, request=req, json=body)
    http = _FakeHTTP(
        error=httpx.HTTPStatusError(str(status), request=req, response=resp)
    )
    with pytest.raises(TelephonyAPIError) as exc:
        await TelephonyNamespace(http).ivr_flows.attach("+9180", 99)
    assert exc.value.status_code == status and exc.value.code == code
    if "message" in body:
        assert exc.value.message == body["message"]


def test_sync_client_exposes_ivr_flows():
    from unpod.client import _SyncTelephonyNamespace

    sync = _SyncTelephonyNamespace(
        TelephonyNamespace(_FakeHTTP({("GET", _p("list_ivr_flows")): _env([FLOW])}))
    )
    assert [f.name for f in sync.ivr_flows.list()] == ["Support line"]
    assert callable(sync.ivr_flows.attach) and callable(sync.ivr_flows.detach)
