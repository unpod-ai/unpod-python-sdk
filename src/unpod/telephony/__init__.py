"""Phone numbers and phone calls on Unpod: ``client.telephony``.

What lives here:

- ``client.numbers.attach`` / ``detach``  attach numbers to an agent, a dashboard agent, an application
  or nobody (``type=``), and detach them
- ``client.telephony.numbers``  list your numbers
- ``client.telephony.applications``  answer / hangup URLs, and the numbers connected to them
- ``client.telephony.overview()``  per-number status (is it linked, which agent)
- ``client.telephony.calls``  start a call (an agent call, or a raw leg you control) and control live calls
  yourself (preview, see ``calls.py``)
- ``client.telephony.rooms``  multi-party rooms: phones, browsers, AI bots (preview, see ``rooms.py``)
- ``client.telephony.records``  finished calls with every leg (see ``records.py``)
- ``client.telephony.inbound``  what happens when someone calls your number (preview)
- ``client.telephony.ivr_flows``  IVR call menus the call server runs for a number (preview, see ``ivr_flows.py``)
- ``client.telephony.webhook_secret`` + :func:`parse_call_event`  signed call events
- ``client.telephony.trunks``  bring your own SIP carrier (beta)

Quick start (reads ``UNPOD_BASE_URL``, ``UNPOD_PLATFORM_TOKEN`` and
``UNPOD_ORG_HANDLE`` from the environment or a ``.env`` file)::

    from unpod import Client

    with Client() as client:
        free = [n.number for n in client.telephony.numbers.list()
                if n.status == "not_assigned"]
        res = client.numbers.attach(free[0], "agent", agent_id="paradise")
        print(res.numbers[0].ok, res.numbers[0].error)

Auth: telephony is org-scoped, so it needs ``TokenAuth``/``JWTAuth`` with an org
handle (``UNPOD_PLATFORM_TOKEN`` + ``UNPOD_ORG_HANDLE``). A Bearer
``UNPOD_API_KEY`` alone is refused.

Not to be confused with ``client.numbers`` / ``client.trunks``, an older surface
on a different service. Guide: ``docs/08-telephony.md``.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field, model_validator

from unpod.management._http import AsyncHTTPClient, unwrap_data
from unpod.telephony.answer import Response as AnswerResponse
from unpod.telephony.applications import (
    Application,
    ApplicationList,
    ApplicationNumberResult,
    ApplicationNumbersResult,
    ApplicationsResource,
)
from unpod.telephony.calls import (
    CALL_API_PATHS,
    CallList,
    CallsResource,
    CallStream,
    InboundConfig,
    InboundResource,
    Leg,
    PlayResult,
    Recording,
    StreamStartResult,
    TelephonyAPIError,
    TelephonyCall,
    Voicemail,
    WebhookSecret,
    WebhookSecretResource,
)
from unpod.telephony.events import (
    STREAM_DEGRADED,
    STREAM_EVENTS,
    STREAM_FAILED,
    STREAM_STARTED,
    STREAM_STOPPED,
    CallEvent,
    DigitsRequest,
    EventName,
    WebhookSignatureError,
    parse_call_event,
    parse_digits_request,
    verify_signature,
)
from unpod.telephony.ivr_flows import (
    IvrFlow,
    IvrFlowAttachment,
    IvrFlowNode,
    IvrFlowsResource,
)
from unpod.telephony.records import (
    CallRecord,
    CallRecordPage,
    RecordLeg,
    RecordsResource,
)
from unpod.telephony.rooms import (
    Room,
    RoomMember,
    RoomMemberAdded,
    RoomRecording,
    RoomsResource,
    RoomToken,
)


def _as_number_list(numbers: str | Sequence[str]) -> list[str]:
    """Coerce one E.164 number or a sequence of them to ``list[str]``.

    A bare ``str`` is ONE number, never iterated character-by-character
    (``list("+91…")`` → ``["+", "9", "1", …]`` is the trap this guards).
    """
    if isinstance(numbers, str):
        return [numbers]
    return [str(n) for n in numbers]


# ── models ───────────────────────────────────────────────────────────────────


class Number(BaseModel):
    """A phone number and whether you can attach it.

    ``number`` is E.164 (``+919876543210``); every method on
    ``client.telephony.numbers`` takes this, never an internal id.

    ``status``:

    - ``"not_assigned"``  free in the pool, attachable
    - ``"assigned"``      attached to your org
    - ``"closed"``        not attachable (for example, inactive)

    ``not_assigned`` always means an attach can succeed: a free but inactive
    number reports ``closed``.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    number: str | None = None
    status: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _derive_status(cls, data):
        """Derive ``status`` from the API's ``state`` + ``active`` fields.

        The API sends ``state`` as ``"ASSIGNED"`` / ``"NOT_ASSIGNED"``.
        """
        if not isinstance(data, dict) or "status" in data:
            return data
        state = str(data.get("state") or "").upper()
        active = data.get("active", True)
        if state == "ASSIGNED":
            data["status"] = "assigned"
        elif state == "NOT_ASSIGNED" and active:
            data["status"] = "not_assigned"
        else:
            data["status"] = "closed"
        return data


class Trunk(BaseModel):
    """Your own SIP carrier trunk (beta). Secrets come back masked.

    Not needed for Unpod numbers: use ``client.numbers.attach``.
    """

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    id: int
    name: str | None = None
    sip_url: str | None = None
    transport: str | None = None
    port: str | None = None
    auth_username: str | None = None
    auth_password: str | None = None  # masked
    allowed_ips: str | None = None
    active: bool | None = None


class OriginEndpoint(BaseModel):
    """Where your carrier sends inbound calls: the ingress host and the numbers."""

    model_config = ConfigDict(extra="allow")

    ingress: str = ""
    dids: list[str] = Field(default_factory=list)
    accepted_source_ips: list[str] = Field(default_factory=list)
    region: str | None = None


class NumberResult(BaseModel):
    """Outcome for one number of an attach/detach.

    Attach and detach are partial-success: check ``ok`` and ``error`` on every
    item, since one number can fail while another succeeds.
    """

    model_config = ConfigDict(extra="allow")

    number_id: int
    number: str | None = None
    connection_state: str | None = None
    agent_id: str | None = None  # set when the number is attached to an agent
    kind: str | None = (
        None  # what the number was attached as: agent, pipeline, human_call, application
    )
    application_id: int | None = (
        None  # set when the number is connected to an application
    )
    ok: bool = False
    error: str | None = None


class AttachResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    trunk_id: int
    origin_endpoint: OriginEndpoint = Field(default_factory=OriginEndpoint)
    numbers: list[NumberResult] = Field(default_factory=list)
    message: str | None = None


class DetachResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    trunk_id: int
    numbers: list[NumberResult] = Field(default_factory=list)
    message: str | None = None


class AgentAttachResult(BaseModel):
    """Result of :meth:`NumbersResource.attach`; one ``NumberResult`` per number."""

    model_config = ConfigDict(extra="allow")

    agent_id: str | None = None
    numbers: list[NumberResult] = Field(default_factory=list)
    message: str | None = None


class AgentDetachResult(BaseModel):
    """Result of :meth:`NumbersResource.detach`; one ``NumberResult`` per number."""

    model_config = ConfigDict(extra="allow")

    numbers: list[NumberResult] = Field(default_factory=list)
    message: str | None = None


class NumberOverview(BaseModel):
    """Status of one number: is it linked, what answers it, is it in sync.

    A number whose ``connection_state`` is ``"NOT_LINKED"`` cannot place calls yet.
    """

    model_config = ConfigDict(extra="allow")

    number: str | None = None
    number_id: int | None = None
    bridge_slug: str | None = None
    connection_state: str | None = None
    termination_kind: str | None = None
    agent_id: str | None = None
    provider: str | None = None
    sync_state: str | None = None
    in_sync: bool | None = None


# ── attach types ─────────────────────────────────────────────────────────────

#: What ``client.numbers.attach(type=...)`` accepts, and the backend ``attach_type`` each one
#: becomes. The backend calls a supervoice agent ``pipeline`` and a dashboard agent ``agent``; the SDK
#: names them for what they are so ``agent_id`` is never ambiguous.
ATTACH_TYPES: dict[str, str] = {
    "agent": "pipeline",  # a supervoice agent (what ``client.agents`` creates)
    "pilot": "agent",  # a dashboard (Pilot) agent
    "application": "application",  # the answer / hangup URLs of a telephony application
    "human_call": "human_call",  # no agent: your own app drives the calls
    "pipeline": "pipeline",  # the backend's name for ``agent``, accepted as an alias
}


#: ``attach_type`` values the older ``client.telephony.numbers.attach`` sends to the server.
_OLD_ATTACH_TYPES = frozenset({"agent", "pipeline", "human_call", "application"})


def _required_numbers(numbers: str | Sequence[str]) -> list[str]:
    """``numbers`` as a list of non-blank strings, else ``ValueError`` (used by the new attach and detach)."""
    items = (
        [numbers] if isinstance(numbers, str) else list(numbers)
    )  # raw: no str() coercion
    if not items or not all(isinstance(n, str) and n.strip() for n in items):
        raise ValueError("numbers must be one E.164 number or a non-empty list of them")
    return items


def _attach_body(
    numbers: str | Sequence[str],
    type: str,
    *,
    agent_id: str | None,
    application_id: int | None,
    channels_count: int | None,
    product_id: str | None,
    bridge_slug: str | None,
    region: str | None,
) -> dict:
    """The request body for ``client.numbers.attach``. Every mistake raises before any request."""
    attach_type = ATTACH_TYPES.get(type) if isinstance(type, str) else None
    if attach_type is None:
        raise ValueError(f"type must be one of {sorted(ATTACH_TYPES)}, got {type!r}")
    agent_id = agent_id.strip() if isinstance(agent_id, str) else agent_id
    if type in ("agent", "pipeline", "pilot"):
        if not agent_id:
            raise ValueError(f"type={type!r} needs agent_id")
        if application_id is not None:
            raise ValueError(f"type={type!r} takes agent_id, not application_id")
    elif type == "application":
        if application_id is None:
            raise ValueError("type='application' needs application_id")
        if agent_id:
            raise ValueError("an application number has no agent: omit agent_id")
    else:  # human_call
        if agent_id or application_id is not None:
            raise ValueError("a human_call number has no agent or application")
    if channels_count is not None and channels_count < 1:
        raise ValueError("channels_count must be at least 1")

    body: dict = {"numbers": _required_numbers(numbers), "attach_type": attach_type}
    if type in ("agent", "pipeline"):
        body["supervoice_agent_id"] = agent_id
    elif type == "pilot":
        body["agent_id"] = agent_id
    elif type == "application":
        body["application_id"] = application_id
    if channels_count is not None:
        body["channels_count"] = channels_count
    if product_id is not None:
        body["product_id"] = product_id
    if bridge_slug is not None:
        body["bridge_slug"] = bridge_slug
    if region is not None:
        body["region"] = region
    return body


# ── resources ────────────────────────────────────────────────────────────────


class NumbersResource:
    """``client.telephony.numbers``: list, attach and detach your numbers."""

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http

    async def list(self) -> list[Number]:
        """The free pool plus your org's own numbers (never another org's).

        Pick ``status == "not_assigned"`` to find a number you can attach.
        """
        resp = unwrap_data(
            await self._http.get(
                "/telephony/numbers/", params={"include_assigned": "true"}
            )
        )
        return [Number(**item) for item in (resp or [])]

    async def attach(
        self,
        numbers: str | Sequence[str],
        *,
        agent_id: str | None = None,
        attach_type: str | None = None,
        pipe_id: str | None = None,
        application_id: int | None = None,
        bridge_slug: str | None = None,
        region: str | None = None,
    ) -> AgentAttachResult:
        """Attach one or more numbers so calls to them are answered.

        Args:
            numbers: One E.164 number (``"+919876543210"``) or a list of them.
            agent_id: The agent that answers (for ``attach_type="agent"``).
            attach_type: Who answers the number:
                ``"agent"`` (default) your AI agent;
                ``"pipeline"`` a speech pipe, needs ``pipe_id``;
                ``"human_call"`` no agent, your app drives calls through
                ``client.telephony.calls`` / ``inbound`` (omit ``agent_id``);
                ``"application"`` no agent, inbound and outbound calls use the
                answer and hangup URLs of a telephony application (needs
                ``application_id``). Naming ``application_id`` alone is enough.
            pipe_id: Required when ``attach_type="pipeline"``.
            application_id: The application to connect (see
                ``client.telephony.applications``). It must belong to your
                organization. Only valid with ``attach_type="application"``.
            bridge_slug, region: Advanced; leave unset.

        Partial-success: check ``ok``/``error`` on each item of ``result.numbers``.
        A request the server rejects outright raises ``httpx.HTTPStatusError``;
        the reason is in ``e.response.text``.

        :meth:`TelephonyNamespace.attach` is the common method: it names a supervoice agent
        and a dashboard agent separately. Here ``agent_id`` is a dashboard (Pilot) agent.
        """
        if application_id is not None:
            if attach_type is None:
                attach_type = "application"
            elif attach_type != "application":
                raise ValueError(
                    "application_id is only valid with attach_type='application'"
                )
            if agent_id is not None or pipe_id is not None:
                raise ValueError(
                    "an application number has no agent: omit agent_id and pipe_id"
                )
        elif attach_type == "application":
            raise ValueError("attach_type='application' needs application_id")
        if attach_type is not None and attach_type not in _OLD_ATTACH_TYPES:
            raise ValueError(
                f"attach_type must be one of {sorted(_OLD_ATTACH_TYPES)}, got {attach_type!r}"
            )
        if attach_type == "pipeline" and not pipe_id:
            raise ValueError(
                "attach_type='pipeline' needs pipe_id; to attach a supervoice agent use "
                "client.telephony.attach(numbers, 'agent', agent_id=...)"
            )
        if attach_type == "human_call" and (
            agent_id is not None or pipe_id is not None
        ):
            raise ValueError(
                "a human_call number has no agent: omit agent_id and pipe_id"
            )
        body: dict = {"numbers": _as_number_list(numbers)}
        if agent_id is not None:
            body["agent_id"] = agent_id
        if attach_type is not None:
            body["attach_type"] = attach_type
        if pipe_id is not None:
            body["pipe_id"] = pipe_id
        if application_id is not None:
            body["application_id"] = application_id
        if bridge_slug is not None:
            body["bridge_slug"] = bridge_slug
        if region is not None:
            body["region"] = region
        resp = await self._http.post("/telephony/numbers/attach/", json=body)
        return AgentAttachResult(**unwrap_data(resp))

    async def detach(self, numbers: str | Sequence[str]) -> AgentDetachResult:
        """Detach numbers by E.164 number — the inverse of :meth:`attach`.

        Only the numbers are needed. A detached number is released, not deleted,
        so it can be attached again later. Partial-success, like ``attach``.

        """
        resp = await self._http.post(
            "/telephony/numbers/detach/", json={"numbers": _as_number_list(numbers)}
        )
        return AgentDetachResult(**unwrap_data(resp))


class TrunksResource:
    """``client.telephony.trunks``: bring your own SIP carrier (beta).

    Not needed for Unpod numbers: to wire a number to an agent use
    ``client.numbers.attach``. Trunk methods take numeric
    ``number_ids``, not E.164 numbers.
    """

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http

    async def list(self) -> list[Trunk]:
        """List the org's SIP trunks (secrets masked)."""
        resp = unwrap_data(await self._http.get("/telephony/trunks/"))
        return [Trunk(**item) for item in (resp or [])]

    async def create(
        self,
        name: str,
        sip_url: str,
        *,
        username: str | None = None,
        password: str | None = None,
        transport: str | None = None,
        port: str | None = None,
        source_ips: Sequence[str] | None = None,
    ) -> Trunk:
        """Create a SIP trunk. ``source_ips`` is the carrier's inbound IP ACL."""
        body: dict = {"name": name, "sip_url": sip_url}
        if username is not None:
            body["auth_username"] = username
        if password is not None:
            body["auth_password"] = password
        if transport is not None:
            body["transport"] = transport
        if port is not None:
            body["port"] = port
        if source_ips is not None:
            body["source_ips"] = list(source_ips)
        resp = unwrap_data(await self._http.post("/telephony/trunks/", json=body))
        return Trunk(**resp)

    async def get(self, trunk_id: int | str) -> Trunk:
        """Fetch one trunk by id."""
        resp = unwrap_data(await self._http.get(f"/telephony/trunks/{trunk_id}/"))
        return Trunk(**resp)

    async def delete(self, trunk_id: int | str) -> None:
        """Delete a trunk."""
        await self._http.delete(f"/telephony/trunks/{trunk_id}/")

    async def attach_numbers(
        self,
        trunk_id: int | str,
        number_ids: Sequence[int],
        *,
        bridge_slug: str | None = None,
        region: str | None = None,
    ) -> AttachResult:
        """Map numbers to a trunk; returns the origin endpoint + per-number results."""
        body: dict = {"number_ids": list(number_ids)}
        if bridge_slug is not None:
            body["bridge_slug"] = bridge_slug
        if region is not None:
            body["region"] = region
        resp = await self._http.post(
            f"/telephony/trunks/{trunk_id}/attach-numbers/", json=body
        )
        return AttachResult(**unwrap_data(resp))

    async def detach_numbers(
        self, trunk_id: int | str, number_ids: Sequence[int]
    ) -> DetachResult:
        """Unmap numbers from a trunk."""
        resp = await self._http.post(
            f"/telephony/trunks/{trunk_id}/detach-numbers/",
            json={"number_ids": list(number_ids)},
        )
        return DetachResult(**unwrap_data(resp))


class TelephonyNamespace:
    """``client.telephony``: ``numbers``, ``applications``, ``calls``, ``rooms``, ``records``, ``inbound``,
    ``ivr_flows``, ``webhook_secret``, ``trunks`` (beta) and :meth:`overview`."""

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http
        self.numbers = NumbersResource(http)
        self.applications = ApplicationsResource(http)
        self.trunks = TrunksResource(http)
        self.calls = CallsResource(http)
        self.rooms = RoomsResource(http)
        self.records = RecordsResource(http)
        self.inbound = InboundResource(http)
        self.ivr_flows = IvrFlowsResource(http)
        self.webhook_secret = WebhookSecretResource(http)

    async def attach(
        self,
        numbers: str | Sequence[str],
        type: str,
        *,
        agent_id: str | None = None,
        application_id: int | None = None,
        channels_count: int | None = None,
        product_id: str | None = None,
        bridge_slug: str | None = None,
        region: str | None = None,
    ) -> AgentAttachResult:
        """Attach one or more numbers so calls to them are answered. The one way to attach.

        ``type`` says what answers the numbers:

        - ``"agent"``: your supervoice agent (what ``client.agents`` creates). Pass ``agent_id``.
        - ``"pilot"``: a dashboard (Pilot) agent. Pass ``agent_id``.
        - ``"application"``: the answer and hangup URLs of a telephony application
          (``client.telephony.applications``). Pass ``application_id``.
        - ``"human_call"``: nobody answers; your own app drives the calls with
          ``client.telephony.calls`` and ``inbound``. Pass nothing else.

        ``numbers`` is one E.164 number or a list of them. All numbers in one call get the
        same target; for different targets make one call per target. The call is
        partial-success: read ``ok`` and ``error`` on every item of ``result.numbers``. Each
        item also carries ``kind`` and ``application_id``.

        ``channels_count`` is the concurrent channels per number (at least 1; the server
        defaults to 1). ``product_id`` stamps billing and call records; leave it out to take
        the server's default. ``bridge_slug`` and ``region`` are advanced.

        A mistake (an unknown ``type``, a missing or surplus ``agent_id`` / ``application_id``)
        raises ``ValueError`` before any request. A request the server rejects outright raises
        ``httpx.HTTPStatusError``; the reason is in ``e.response.text``.
        """
        body = _attach_body(
            numbers,
            type,
            agent_id=agent_id,
            application_id=application_id,
            channels_count=channels_count,
            product_id=product_id,
            bridge_slug=bridge_slug,
            region=region,
        )
        resp = await self._http.post("/telephony/numbers/attach/", json=body)
        return AgentAttachResult(**unwrap_data(resp))

    async def detach(self, numbers: str | Sequence[str]) -> AgentDetachResult:
        """Detach numbers by E.164 number, whatever they were attached to.

        The number is released, not deleted, so it can be attached again later.
        Partial-success, like :meth:`attach`.
        """
        resp = await self._http.post(
            "/telephony/numbers/detach/", json={"numbers": _required_numbers(numbers)}
        )
        return AgentDetachResult(**unwrap_data(resp))

    async def overview(self) -> list[NumberOverview]:
        """One :class:`NumberOverview` per number of your org."""
        resp = unwrap_data(await self._http.get("/telephony/overview/"))
        return [NumberOverview(**item) for item in (resp or [])]


__all__ = [
    "CallRecord",
    "CallRecordPage",
    "RecordLeg",
    "RecordsResource",
    "CALL_API_PATHS",
    "STREAM_DEGRADED",
    "STREAM_EVENTS",
    "STREAM_FAILED",
    "STREAM_STARTED",
    "STREAM_STOPPED",
    "AgentAttachResult",
    "ATTACH_TYPES",
    "AgentDetachResult",
    "AnswerResponse",
    "Application",
    "ApplicationList",
    "ApplicationNumberResult",
    "ApplicationNumbersResult",
    "ApplicationsResource",
    "AttachResult",
    "CallEvent",
    "CallList",
    "CallStream",
    "CallsResource",
    "DetachResult",
    "DigitsRequest",
    "EventName",
    "InboundConfig",
    "InboundResource",
    "IvrFlow",
    "IvrFlowAttachment",
    "IvrFlowNode",
    "IvrFlowsResource",
    "Leg",
    "Number",
    "NumberOverview",
    "NumberResult",
    "NumbersResource",
    "OriginEndpoint",
    "PlayResult",
    "Recording",
    "Room",
    "RoomMember",
    "RoomMemberAdded",
    "RoomRecording",
    "RoomToken",
    "RoomsResource",
    "StreamStartResult",
    "TelephonyAPIError",
    "TelephonyCall",
    "Voicemail",
    "TelephonyNamespace",
    "Trunk",
    "TrunksResource",
    "WebhookSecret",
    "WebhookSecretResource",
    "WebhookSignatureError",
    "parse_call_event",
    "parse_digits_request",
    "verify_signature",
]
