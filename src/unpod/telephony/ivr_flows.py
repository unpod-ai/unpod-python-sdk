"""IVR flows (preview): ``client.telephony.ivr_flows``.

An IVR flow is a call menu you build once and attach to a number: greet the
caller, take a key press, check opening hours, collect digits, call your API,
transfer, hang up. The call server runs it, so no answer URL of yours is
involved.

A flow is a flat list of nodes. Each node names where each of its outputs goes
in ``to`` (output key -> target node id). Node types and their outputs:

- ``start``: ``next``
- ``play``: speaks ``prompt`` (an http(s) URL plays that file); ``next``
- ``menu``: one key press (``prompt``, ``timeout``, ``retries``); the key, ``invalid``, ``timeout``.
  A key pressed during the prompt (or a ``play`` just before) is taken at once.
- ``hours``: ``open`` <= now < ``close`` on ``days`` (0=Sun..6=Sat) in the flow's timezone; ``open`` / ``closed``
- ``input``: up to ``digits`` digits (0-9 only; ``#`` ends), stored in ``var``; ``valid`` / ``invalid``
- ``api``: an HTTP request to ``endpoint``; ``success`` / ``failure``
- ``transfer``: dial ``number`` (``hold`` music while ringing); ``no answer``
- ``forward``: dial ``number``; the call ends with that leg
- ``voicemail``: ``prompt``, then records the caller's message for up to ``timeout``
  seconds (1-300, default 120; ``#`` ends it); ``next``. Get it with
  ``calls.get_voicemail`` / ``download_voicemail``
- ``hangup``: ``prompt`` then hang up

Prompts fill ``{var}`` from collected variables. An output left unconnected
ends the call.

Example::

    flow = await client.telephony.ivr_flows.create(
        "Support line",
        {"nodes": [
            {"id": "s", "type": "start", "to": {"next": "m"}},
            {"id": "m", "type": "menu", "prompt": "Press 1 for sales.",
             "to": {"1": "t"}},
            {"id": "t", "type": "transfer", "number": "+919811111111", "to": {}},
        ]},
    )
    await client.telephony.ivr_flows.attach("+919000000001", flow.id)
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from unpod.management._http import AsyncHTTPClient, unwrap_data
from unpod.telephony.calls import _call, _path

# ── models ───────────────────────────────────────────────────────────────────


class IvrFlowNode(BaseModel):
    """One node of a flow. Only ``id`` and ``type`` are required; which other
    fields a node uses depends on its type (see the module docs). Builder-only
    fields (``x``, ``y``, ``name``, ...) are kept as they are."""

    model_config = ConfigDict(extra="allow")

    id: str
    type: str
    to: dict[str, str] = Field(default_factory=dict)
    prompt: str | None = None
    opts: list[dict[str, Any]] | None = None
    retries: int | None = None
    timeout: int | None = None
    open: str | None = None
    close: str | None = None
    days: list[int] | None = None
    digits: int | None = None
    var: str | None = None
    endpoint: str | None = None
    number: str | None = None
    hold: str | None = None


class IvrFlow(BaseModel):
    """A stored flow. ``flow`` is ``{"nodes": [...]}`` as saved; ``sbc_id`` is
    the flow's id on the call server. ``sync_state`` is ``"synced"`` once the
    call server has the latest save, ``"pending"`` while it is being retried.
    ``node_count`` is the number of nodes (also set on :meth:`IvrFlowsResource.list`
    items, which carry no ``flow``)."""

    model_config = ConfigDict(extra="allow")

    id: int | str
    name: str = ""
    timezone: str | None = None
    flow: dict[str, Any] = Field(default_factory=dict)
    sbc_id: str | None = None
    sync_state: str | None = None
    node_count: int | None = None
    created_at: str | None = None
    updated_at: str | None = None

    @property
    def nodes(self) -> list[IvrFlowNode]:
        """The flow's nodes, typed."""
        return [IvrFlowNode(**n) for n in self.flow.get("nodes") or []]


class IvrFlowAttachment(BaseModel):
    """The answer to :meth:`IvrFlowsResource.attach` / ``detach``.
    ``sync_state`` is ``"synced"`` once the call server has it, else ``"pending"``."""

    model_config = ConfigDict(extra="allow")

    number: str | None = None
    ivr_flow: int | str | None = None
    sync_state: str | None = None


FlowInput = Mapping[str, Any] | Sequence[IvrFlowNode | Mapping[str, Any]]


def _flow_body(flow: FlowInput) -> dict[str, Any]:
    """``flow`` as ``{"nodes": [...]}``: a mapping with ``nodes``, or the node list."""
    if isinstance(flow, Mapping):
        body = dict(flow)
        nodes = body.get("nodes")
    else:
        body, nodes = {}, flow
    if nodes is None or isinstance(nodes, (str, bytes)):
        raise ValueError('flow must be {"nodes": [...]} or a list of nodes')
    body["nodes"] = [
        n.model_dump(exclude_none=True) if isinstance(n, IvrFlowNode) else dict(n)
        for n in nodes
    ]
    return body


# ── resource ─────────────────────────────────────────────────────────────────


class IvrFlowsResource:
    """``client.telephony.ivr_flows``: create, read, update and delete IVR flows.

    Put a flow on a number with :meth:`attach` (the number's callbacks stay);
    a trunk takes ``{"ivr_flow": flow.id}`` through
    ``client.telephony.inbound``. The server checks the flow when you save it
    and answers 400 naming the bad node; a flow still attached to a number
    cannot be deleted (409).
    """

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http

    async def create(
        self, name: str, flow: FlowInput, timezone: str = "Asia/Kolkata"
    ) -> IvrFlow:
        """Save a new flow. ``flow`` is ``{"nodes": [...]}`` or the node list
        (dicts or :class:`IvrFlowNode`). ``timezone`` is used by ``hours`` nodes."""
        body = {"name": name, "timezone": timezone, "flow": _flow_body(flow)}
        resp = await _call(self._http.post(_path("create_ivr_flow"), json=body))
        return IvrFlow(**unwrap_data(resp))

    async def list(self) -> list[IvrFlow]:
        """Your org's flows, without their nodes: ``flow`` is empty and
        ``nodes`` is ``[]`` on each item (``node_count`` says how many there
        are). Use :meth:`get` for a flow's nodes."""
        resp = await _call(self._http.get(_path("list_ivr_flows")))
        data = unwrap_data(resp)
        if isinstance(data, dict):
            data = data.get("results", data.get("items", []))
        return [IvrFlow(**f) for f in data or []]

    async def get(self, flow_id: int | str) -> IvrFlow:
        """One flow."""
        resp = await _call(self._http.get(_path("get_ivr_flow", flow_id=str(flow_id))))
        return IvrFlow(**unwrap_data(resp))

    async def update(
        self,
        flow_id: int | str,
        *,
        name: str | None = None,
        flow: FlowInput | None = None,
        timezone: str | None = None,
    ) -> IvrFlow:
        """Change a flow; only the fields you pass are sent. Calls in progress
        take the new version at their next step."""
        body: dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if flow is not None:
            body["flow"] = _flow_body(flow)
        if timezone is not None:
            body["timezone"] = timezone
        if not body:
            raise ValueError("update needs at least one of name, flow, timezone")
        resp = await _call(
            self._http.put(_path("update_ivr_flow", flow_id=str(flow_id)), json=body)
        )
        return IvrFlow(**unwrap_data(resp))

    async def delete(self, flow_id: int | str) -> None:
        """Delete a flow (409 while a number or trunk still uses it)."""
        await _call(self._http.delete(_path("delete_ivr_flow", flow_id=str(flow_id))))

    async def attach(self, number: str, flow_id: int | str) -> IvrFlowAttachment:
        """Run flow ``flow_id`` for calls to ``number`` (E.164).

        The flow answers the number in place of its answer URL; the rest of
        its inbound config (status and recording callbacks) is kept. A number
        linked to a telephony application is refused (409): unlink it first.
        Prefer this to
        ``inbound.set_did(number, {"ivr_flow": ...})``, which replaces the
        number's whole inbound config.
        """
        return await self._set_did_flow(number, flow_id)

    async def detach(self, number: str) -> IvrFlowAttachment:
        """Stop running a flow for ``number``. Its other settings stay; with
        no answer URL left, a dev/unpod pilot's number gets the common agent
        answer URL again."""
        return await self._set_did_flow(number, None)

    async def _set_did_flow(
        self, number: str, flow_id: int | str | None
    ) -> IvrFlowAttachment:
        resp = await _call(
            self._http.put(
                _path("set_did_ivr_flow", number=number), json={"ivr_flow": flow_id}
            )
        )
        return IvrFlowAttachment(**(unwrap_data(resp) or {}))


__all__ = [
    "IvrFlow",
    "IvrFlowAttachment",
    "IvrFlowNode",
    "IvrFlowsResource",
]
