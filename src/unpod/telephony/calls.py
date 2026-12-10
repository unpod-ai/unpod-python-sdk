"""Call control (preview): ``client.telephony.calls`` and ``client.telephony.inbound``.

Phone calls you control yourself: dial, bridge two people, play audio, speak
text, transfer, send DTMF, record. These are NOT the AI-agent calls at
``client.calls``.

Words used here:

- call: one conversation (``call_id``); two participants, or more when rooms
  are on for your org (the call then moves into a room, see ``rooms.py``)
- leg: one participant's phone connection in a call (``leg_id``)
- ``from_``: caller ID, must be one of your org's numbers
- ``to``: an E.164 number or a SIP URI

Example::

    call = await client.telephony.calls.create("+919000000001", "+919811111111",
                                               role="agent")
    await client.telephony.calls.add_participant(call.call_id, "+919000000001",
                                                 "+919822222222", role="customer")
    await client.telephony.calls.speak(call.call_id, "Connecting you now.")
    await client.telephony.calls.end(call.call_id)

The call API is off by default: ask Unpod to switch it on for your org, or every
request raises :class:`TelephonyAPIError` 403 ``call_api_disabled``. Requests go
through Unpod's API (``/api/v2/platform/sbc/...``), which checks that the call
belongs to your org; the SDK never talks to the call server directly.
Guide: ``docs/08-telephony.md``.
"""

from __future__ import annotations

import os
import re
import tempfile
import uuid
import warnings
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlencode

import httpx
from pydantic import BaseModel, ConfigDict, Field

from unpod.management._http import AsyncHTTPClient, unwrap_data
from unpod.models import Call

# ── routes ───────────────────────────────────────────────────────────────────

# Every call-control route, relative to the platform base
# (``https://<host>/api/v2/platform``). The server accepts them with or
# without a trailing slash.
CALL_API_PATHS: dict[str, str] = {
    "create_call": "/sbc/v1/calls",
    "connect_call": "/sbc/v1/calls/connect",
    "list_calls": "/sbc/v1/calls",
    "get_call": "/sbc/v1/calls/{call_id}",
    "end_call": "/sbc/v1/calls/{call_id}",
    "hangup_call": "/sbc/v1/calls/{call_id}/hangup",
    "add_participant": "/sbc/v1/calls/{call_id}/participants",
    "remove_participant": "/sbc/v1/calls/{call_id}/participants/{leg_id}",
    "play_audio": "/sbc/v1/calls/{call_id}/play",
    "stop_audio": "/sbc/v1/calls/{call_id}/play",
    "speak": "/sbc/v1/calls/{call_id}/speak",
    "transfer": "/sbc/v1/calls/{call_id}/transfer",
    "transfer_complete": "/sbc/v1/calls/{call_id}/transfer/complete",
    "transfer_cancel": "/sbc/v1/calls/{call_id}/transfer/cancel",
    "send_dtmf": "/sbc/v1/calls/{call_id}/dtmf",
    "hold": "/sbc/v1/calls/{call_id}/hold",
    "unhold": "/sbc/v1/calls/{call_id}/unhold",
    "mute": "/sbc/v1/calls/{call_id}/mute",
    "unmute": "/sbc/v1/calls/{call_id}/unmute",
    "record": "/sbc/v1/calls/{call_id}/record",
    "stop_recording": "/sbc/v1/calls/{call_id}/record",
    "pause_recording": "/sbc/v1/calls/{call_id}/record/pause",
    "resume_recording": "/sbc/v1/calls/{call_id}/record/resume",
    "get_recording": "/sbc/v1/calls/{call_id}/recording",
    "get_voicemail": "/sbc/v1/calls/{call_id}/voicemail",
    "start_stream": "/sbc/v1/calls/{call_id}/stream",
    "list_streams": "/sbc/v1/calls/{call_id}/stream",
    "stop_streams": "/sbc/v1/calls/{call_id}/stream",
    "get_stream": "/sbc/v1/calls/{call_id}/stream/{stream_id}",
    "stop_stream": "/sbc/v1/calls/{call_id}/stream/{stream_id}",
    "set_did_inbound": "/sbc/v1/dids/{number}/inbound",
    "get_did_inbound": "/sbc/v1/dids/{number}/inbound",
    "set_trunk_inbound": "/sbc/v1/trunks/{name}/inbound",
    "get_trunk_inbound": "/sbc/v1/trunks/{name}/inbound",
    # IVR flows: paths follow unpod-os SIP-980 (``/sbc/v1/ivr-flows``).
    "create_ivr_flow": "/sbc/v1/ivr-flows",
    "list_ivr_flows": "/sbc/v1/ivr-flows",
    "get_ivr_flow": "/sbc/v1/ivr-flows/{flow_id}",
    "update_ivr_flow": "/sbc/v1/ivr-flows/{flow_id}",
    "delete_ivr_flow": "/sbc/v1/ivr-flows/{flow_id}",
    "set_did_ivr_flow": "/sbc/v1/dids/{number}/ivr-flow",
    "create_room": "/sbc/v1/rooms",
    "list_rooms": "/sbc/v1/rooms",
    "get_room": "/sbc/v1/rooms/{room_id}",
    "end_room": "/sbc/v1/rooms/{room_id}",
    "add_member": "/sbc/v1/rooms/{room_id}/members",
    "remove_member": "/sbc/v1/rooms/{room_id}/members/{member_id}",
    "mute_member": "/sbc/v1/rooms/{room_id}/members/{member_id}/mute",
    "hold_member": "/sbc/v1/rooms/{room_id}/members/{member_id}/hold",
    "set_member_role": "/sbc/v1/rooms/{room_id}/members/{member_id}/role",
    "create_room_token": "/sbc/v1/rooms/{room_id}/tokens",
    "start_room_recording": "/sbc/v1/rooms/{room_id}/recording",
    "stop_room_recording": "/sbc/v1/rooms/{room_id}/recording",
    "get_webhook_secret": "/sbc/webhook-secret",
    "reveal_webhook_secret": "/sbc/webhook-secret/reveal",
    "rotate_webhook_secret": "/sbc/webhook-secret/rotate",
}


def _caller_or_callee(method: str, leg: str | None, leg_id: str | None) -> str | None:
    """``leg`` for the SBC body: ``"caller"``/``"callee"``; ``leg_id`` is a deprecated alias."""
    if leg_id is not None:
        if leg is not None:
            raise ValueError("pass leg or leg_id, not both")
        warnings.warn(
            f"{method}(leg_id=...) is deprecated; use leg='caller'|'callee'",
            DeprecationWarning,
            stacklevel=3,
        )
        leg = leg_id
    if leg is not None and leg not in ("caller", "callee"):
        raise ValueError('leg must be "caller" or "callee"')
    return leg


def _path(op: str, **params: str) -> str:
    """Build the route for ``op``, URL-quoting each path parameter.

    Quoting matters for E.164 numbers (``+``) and SIP-ish trunk names.
    """
    return CALL_API_PATHS[op].format(
        **{k: quote(str(v), safe="") for k, v in params.items()}
    )


# ── errors ───────────────────────────────────────────────────────────────────


class TelephonyAPIError(Exception):
    """An error response from the telephony call API.

    ``code`` is the machine code from the contract's ``{"error", "code"}`` body
    (``bad_request``, ``not_found``, ``conflict``, ``participant_limit``,
    ``not_supported``, ``tts_unavailable``, ``rate_limited`` ...). Branch on it,
    not on ``message``. ``code`` is ``None`` when the body had no code.

    ``retry_after`` is the response's ``Retry-After`` in seconds, when it sent
    one; wait that long before sending the request again. Which error it is:

    - ``429`` ``too_many_requests``: the org's call window is full (``limit``
      ``calls_per_window``, with ``limit_value``, ``window_secs``), or, for an
      org without a window, its calls-per-second limit ("CPS limit reached").
    - ``403`` ``forbidden``, message "channel limit reached": the org's
      channels are full (``channels_total``, ``channels_live``, ``queued``).
      No ``Retry-After``.
    - ``503`` ``node_capacity``: the node is at capacity or stopping.

    Branch on ``code`` / ``limit``, not on ``message``.

    Optional typed fields, ``None`` when the response did not carry them. From
    the headers: ``rate_limit`` (``X-RateLimit-Limit``), ``rate_limit_remaining``
    (``X-RateLimit-Remaining``), ``channels_free`` (``X-Channels-Free``). From
    the body: ``limit``, ``limit_value``, ``window_secs``, ``channels_total``,
    ``channels_live``, ``queued``.
    """

    def __init__(
        self,
        status_code: int,
        code: str | None,
        message: str,
        body: Any = None,
        *,
        retry_after: float | None = None,
        rate_limit: int | None = None,
        rate_limit_remaining: int | None = None,
        channels_free: int | None = None,
        limit: str | None = None,
        limit_value: int | None = None,
        window_secs: int | None = None,
        channels_total: int | None = None,
        channels_live: int | None = None,
        queued: int | None = None,
    ) -> None:
        super().__init__(f"{status_code} {code or 'error'}: {message}")
        self.status_code = status_code
        self.code = code
        self.message = message
        self.body = body
        self.retry_after = retry_after
        self.rate_limit = rate_limit
        self.rate_limit_remaining = rate_limit_remaining
        self.channels_free = channels_free
        self.limit = limit
        self.limit_value = limit_value
        self.window_secs = window_secs
        self.channels_total = channels_total
        self.channels_live = channels_live
        self.queued = queued


def _int_or_none(value: Any) -> int | None:
    """An int from a header string or a JSON number; ``None`` otherwise."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _retry_after_secs(value: str | None) -> float | None:
    """``Retry-After`` in seconds; ``None`` when absent or not a number of
    seconds (the HTTP-date form is not used by the call API)."""
    if not value:
        return None
    try:
        secs = float(value.strip())
    except ValueError:
        return None
    return secs if secs >= 0 else None


def _to_api_error(exc: httpx.HTTPStatusError) -> TelephonyAPIError:
    """Map an HTTP error onto :class:`TelephonyAPIError`.

    Accepts the SuperSBC shape ``{"error", "code"}`` (passed through by the
    proxy), the proxy's own ``{"detail": "<code>", "message"}`` (for example
    ``call_api_disabled``, ``from_not_owned``) and the backend-core envelope
    ``{"status_code", "message", "data"}``.
    """
    resp = exc.response
    try:
        body = resp.json()
    except ValueError:
        body = resp.text
    code: str | None = None
    message = resp.reason_phrase or "error"
    if isinstance(body, dict):
        inner = body.get("data") if isinstance(body.get("data"), dict) else {}
        # SuperSBC: {"error", "code"}; the proxy's own: {"detail": code, "message"}.
        detail = body.get("detail") if isinstance(body.get("detail"), str) else None
        code = body.get("code") or inner.get("code") or detail
        message = str(
            body.get("error")
            or body.get("message")
            or inner.get("error")
            or detail
            or message
        )
    fields = body if isinstance(body, dict) else {}
    limit = fields.get("limit")
    return TelephonyAPIError(
        resp.status_code,
        code,
        message,
        body,
        retry_after=_retry_after_secs(resp.headers.get("Retry-After")),
        rate_limit=_int_or_none(resp.headers.get("X-RateLimit-Limit")),
        rate_limit_remaining=_int_or_none(resp.headers.get("X-RateLimit-Remaining")),
        channels_free=_int_or_none(resp.headers.get("X-Channels-Free")),
        limit=limit if isinstance(limit, str) else None,
        limit_value=_int_or_none(fields.get("limit_value")),
        window_secs=_int_or_none(fields.get("window_secs")),
        channels_total=_int_or_none(fields.get("channels_total")),
        channels_live=_int_or_none(fields.get("channels_live")),
        queued=_int_or_none(fields.get("queued")),
    )


async def _call(coro: Any) -> Any:
    try:
        return await coro
    except httpx.HTTPStatusError as exc:
        raise _to_api_error(exc) from exc


# ── models ───────────────────────────────────────────────────────────────────
# The contract is a draft, so models accept fields they do not know yet.


class Leg(BaseModel):
    """One participant leg of a call."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    leg_id: str
    call_id: str | None = None
    role: str | None = None
    to: str | None = None
    from_: str | None = Field(default=None, alias="from")
    state: str | None = None  # initiated, ringing, early_media, answered, hungup
    initiated_at: str | None = None
    answered_at: str | None = None
    hangup_at: str | None = None
    hangup_cause: str | None = None
    sip_code: int | None = None


class TelephonyCall(BaseModel):
    """A call you control and its legs (participants): two, or more in a room."""

    model_config = ConfigDict(extra="allow")

    call_id: str
    # initiated, queued (waiting in the org's call window), ringing, talking, ended
    state: str | None = None
    queue_position: int | None = None  # set while state is "queued"
    direction: str | None = None
    legs: list[Leg] = Field(default_factory=list)
    metadata: dict[str, str] = Field(default_factory=dict)
    # The call this one is bridged to (add-participant), either way round.
    bridged_with: str | None = None
    # On a participant: the call it was added to (Exotel ``ParentCallSid``).
    parent_call_id: str | None = None


class CallList(BaseModel):
    """One page of :meth:`CallsResource.list`."""

    model_config = ConfigDict(extra="allow")

    items: list[TelephonyCall] = Field(default_factory=list)
    page: int | None = None
    page_size: int | None = None
    total: int | None = None


class PlayResult(BaseModel):
    """Result of ``play_audio`` / ``speak``; pass ``play_id`` to ``stop_audio``."""

    model_config = ConfigDict(extra="allow")

    play_id: str | None = None


class Recording(BaseModel):
    """Recording metadata: one two-channel WAV (leg A left, leg B right)."""

    model_config = ConfigDict(extra="allow")

    call_id: str
    available: bool = False
    url: str | None = None
    format: str | None = None
    channels: int | None = None
    duration_secs: int | None = None


class Voicemail(BaseModel):
    """The message a caller left in an IVR flow's voicemail step: one mono WAV."""

    model_config = ConfigDict(extra="allow")

    call_id: str
    available: bool = False
    url: str | None = None
    format: str | None = None
    channels: int | None = None
    duration_secs: int | None = None


class CallStream(BaseModel):
    """One audio stream of a live call (``GET /calls/{id}/stream``).

    ``status`` is ``in-progress``, ``stopped`` or ``failed``; ``duration`` is
    in seconds; ``status_reason`` says why it ended (``api_request``,
    ``call_hangup``, ``stream_timeout``, ``connection_failed`` ...).
    """

    model_config = ConfigDict(extra="allow")

    stream_id: str
    call_uuid: str | None = None
    service_url: str | None = None
    status: str | None = None
    bidirectional: bool | None = None
    audio_track: str | None = None
    content_type: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    duration: int | None = None
    status_reason: str | None = None


class StreamStartResult(BaseModel):
    """Result of :meth:`CallsResource.start_stream` (HTTP 202)."""

    model_config = ConfigDict(extra="allow")

    stream_id: str
    message: str | None = None


class InboundConfig(BaseModel):
    """What happens on an inbound call, for a trunk or for one number.

    ``answer_url`` is your app that answers the call; ``answer_fallback``
    (``"static_routing"`` or ``"reject_503"``) applies when it fails. All URLs
    must be public https.

    ``ivr_flow`` is the id of one of your IVR flows
    (``client.telephony.ivr_flows``): the call server runs that flow instead
    of fetching an answer URL. Set ``answer_url`` or ``ivr_flow``, not both.
    """

    model_config = ConfigDict(extra="allow")

    answer_url: str | None = None
    ivr_flow: int | str | None = None
    answer_method: Literal["POST", "GET"] | None = None
    answer_timeout_ms: int | None = None
    answer_fallback: Literal["static_routing", "reject_503"] | None = None
    status_callback_url: str | None = None
    status_callback_method: Literal["POST", "GET"] | None = None
    status_callback_format: Literal["form", "json"] | None = None
    recording_callback_url: str | None = None
    record: bool | None = None
    tts_voice: str | None = None
    tts_language: str | None = None


# ── helpers ──────────────────────────────────────────────────────────────────


_STATUS_CALLBACK_EVENTS = (
    "mpc-state-changes",
    "participant-state-changes",
    "leg-state-changes",
)
_SIP_HEADER_KEY = re.compile(r"^[A-Za-z0-9-]{1,32}$")


def _sip_headers_str(value: str | Mapping[str, str]) -> str:
    """Serialize ``sip_headers`` to the wire form ``"k1=v1,k2=v2"``.

    The SBC adds ``X-PH-<k>`` on the carrier INVITE. Limits: keys
    ``[A-Za-z0-9-]`` up to 32 chars, values up to 256 chars, at most 10. The
    wire form cannot carry ``,`` in a value, so it is rejected here.
    A string is passed through after the same checks.
    """
    if isinstance(value, str):
        pairs = []
        for part in value.split(","):
            k, sep, v = part.partition("=")
            if not sep:
                raise ValueError("sip_headers string must look like 'k1=v1,k2=v2'")
            pairs.append((k, v))
    else:
        pairs = [(str(k), str(v)) for k, v in value.items()]
    if not pairs or len(pairs) > 10:
        raise ValueError("sip_headers needs between 1 and 10 headers")
    for k, v in pairs:
        if not _SIP_HEADER_KEY.match(k):
            raise ValueError(
                f"invalid sip_headers key {k!r}: use [A-Za-z0-9-], max 32 chars"
            )
        if len(v) > 256 or "," in v:
            raise ValueError(
                f"invalid sip_headers value for {k!r}: max 256 chars, no commas"
            )
    return ",".join(f"{k}={v}" for k, v in pairs)


def _status_events_str(value: str | Sequence[str]) -> str:
    """Serialize ``status_callback_events`` to a comma list of known event groups."""
    items = (
        [p.strip() for p in value.split(",")] if isinstance(value, str) else list(value)
    )
    if not items:
        raise ValueError("status_callback_events must not be empty")
    for item in items:
        if item not in _STATUS_CALLBACK_EVENTS:
            raise ValueError(
                f"unknown status_callback_events value {item!r}; "
                f"use any of {', '.join(_STATUS_CALLBACK_EVENTS)}"
            )
    return ",".join(items)


#: The agent-call route. It lives on the speech plane, addressed from the host root like every
#: other backend-core ``/api/`` path (``AsyncHTTPClient._url`` keeps it off the telephony base).
_AGENT_CALLS = "/api/v2/platform/speech/v1/calls"

#: What ``type=`` accepts for ``calls.create``. ``"human"`` is a call your own app controls (the SBC call
#: API); ``"agent"`` is an agent call (the speech route). ``"human_call"`` is the attach type's name for
#: the same idea and is accepted as an alias.
_CALL_TYPES = {"agent": "agent", "human": "human", "human_call": "human"}


def _call_type(
    type: str | None,
    agent_id: str | None,
    pipe_id: str | None,
    instructions: str | None,
    data: dict[str, Any] | None,
) -> str:
    """``"agent"`` or ``"human"``, and every contradiction raises before any request.

    An explicit ``type`` decides. Left out, it is inferred the way it always was: an agent id (or pipe
    id) means an agent call, anything else a human call, so existing ``calls.create(from_, to)`` callers
    are unchanged.
    """
    if type is None:
        kind = "agent" if (agent_id or pipe_id) else "human"
    else:
        kind = _CALL_TYPES.get(type.strip().lower()) if isinstance(type, str) else None
        if kind is None:
            raise ValueError(f"type must be 'agent' or 'human', got {type!r}")
    if kind == "agent":
        if not (agent_id or pipe_id):
            raise ValueError("type='agent' needs agent_id (or pipe_id)")
    elif agent_id or pipe_id or instructions is not None or data is not None:
        raise ValueError(
            "a human call has no agent: drop agent_id, pipe_id, instructions and data, "
            "or use type='agent'"
        )
    return kind


def _agent_call_body(
    from_: str | None,
    to: str,
    *,
    agent_id: str | None,
    pipe_id: str | None,
    instructions: str | None,
    data: dict[str, Any] | None,
) -> dict[str, Any]:
    """The body of an agent call. The agent route names the numbers ``to_number`` / ``from_number``."""
    body: dict[str, Any] = {"to_number": to}
    if from_ is not None:
        body["from_number"] = from_
    if agent_id:
        body["agent_id"] = agent_id
    if pipe_id:
        body["pipe_id"] = pipe_id
    if instructions is not None:
        body["instructions"] = instructions
    if data is not None:
        body["data"] = data
    return body


def _leg_body(
    from_: str,
    to: str,
    *,
    role: str | None,
    caller_name: str | None,
    friendly_name: str | None,
    ring_timeout: int | None,
    dial_music: str | None,
    status_callback_url: str | None,
    status_callback_method: str | None,
    status_callback_format: str | None,
    recording_callback_url: str | None,
    record: bool | None,
    record_participant_track: bool | None,
    answer_url: str | None,
    answer_method: str | None,
    metadata: dict[str, str] | None,
    time_limit: int | None = None,
    sip_headers: str | Mapping[str, str] | None = None,
    fallback_url: str | None = None,
    fallback_method: str | None = None,
    status_callback_events: str | Sequence[str] | None = None,
    end_mpc_on_exit: bool | None = None,
) -> dict[str, Any]:
    """Request body shared by ``create`` and ``add_participant`` (``LegOptions``)."""
    if time_limit is not None and not 1 <= time_limit <= 86400:
        raise ValueError("time_limit must be between 1 and 86400 seconds")
    if fallback_url is not None and answer_url is None:
        raise ValueError("fallback_url requires answer_url")
    if fallback_method is not None and fallback_url is None:
        raise ValueError("fallback_method requires fallback_url")
    body: dict[str, Any] = {"from": from_, "to": to}
    optional = {
        "role": role,
        "caller_name": caller_name,
        "friendly_name": friendly_name,
        "ring_timeout": ring_timeout,
        "dial_music": dial_music,
        "status_callback_url": status_callback_url,
        "status_callback_method": status_callback_method,
        "status_callback_format": status_callback_format,
        "recording_callback_url": recording_callback_url,
        "record": record,
        "record_participant_track": record_participant_track,
        "answer_url": answer_url,
        "answer_method": answer_method,
        "metadata": metadata,
        "time_limit": time_limit,
        "sip_headers": _sip_headers_str(sip_headers)
        if sip_headers is not None
        else None,
        "fallback_url": fallback_url,
        "fallback_method": fallback_method,
        "status_callback_events": (
            _status_events_str(status_callback_events)
            if status_callback_events is not None
            else None
        ),
        "end_mpc_on_exit": end_mpc_on_exit,
    }
    body.update({k: v for k, v in optional.items() if v is not None})
    return body


def _stream_body(
    service_url: str,
    *,
    bidirectional: bool | None,
    audio_track: str | None,
    content_type: str | None,
    stream_timeout: int | None,
    status_callback_url: str | None,
    status_callback_method: str | None,
    extra_headers: str | Mapping[str, str] | None,
    keep_call_alive: bool | None,
) -> dict[str, Any]:
    from unpod.telephony.stream import stream_options  # imported here to avoid a cycle

    body: dict[str, Any] = {"service_url": service_url}
    body.update(
        stream_options(
            service_url,
            bidirectional=bidirectional,
            audio_track=audio_track,
            content_type=content_type,
            stream_timeout=stream_timeout,
            status_callback_method=status_callback_method,
            extra_headers=extra_headers,
        )
    )
    if status_callback_url:
        body["status_callback_url"] = status_callback_url
    if keep_call_alive is not None:
        body["keep_call_alive"] = keep_call_alive
    return body


def _idempotency_headers(key: str | None) -> dict[str, str]:
    """A fresh key per SDK call unless the caller passes one.

    Pass your own key when you retry a request yourself, so the server returns
    the first result instead of dialing a second time.
    """
    return {"Idempotency-Key": key or str(uuid.uuid4())}


def _with_query(path: str, params: dict[str, Any]) -> str:
    query = {k: v for k, v in params.items() if v is not None}
    return f"{path}?{urlencode(query)}" if query else path


# ── resources ────────────────────────────────────────────────────────────────


class CallsResource:
    """``client.telephony.calls``: start and control phone calls yourself."""

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http

    async def create(
        self,
        from_: str | None = None,
        to: str | None = None,
        *,
        type: Literal["agent", "human"] | None = None,
        agent_id: str | None = None,
        pipe_id: str | None = None,
        instructions: str | None = None,
        data: dict[str, Any] | None = None,
        role: str | None = None,
        caller_name: str | None = None,
        friendly_name: str | None = None,
        ring_timeout: int | None = None,
        dial_music: str | None = None,
        status_callback_url: str | None = None,
        status_callback_method: Literal["POST", "GET"] | None = None,
        status_callback_format: Literal["form", "json"] | None = None,
        recording_callback_url: str | None = None,
        record: bool | None = None,
        record_participant_track: bool | None = None,
        answer_url: str | None = None,
        answer_method: Literal["POST", "GET"] | None = None,
        metadata: dict[str, str] | None = None,
        time_limit: int | None = None,
        sip_headers: str | Mapping[str, str] | None = None,
        fallback_url: str | None = None,
        fallback_method: Literal["POST", "GET"] | None = None,
        status_callback_events: str | Sequence[str] | None = None,
        end_mpc_on_exit: bool | None = None,
        idempotency_key: str | None = None,
    ) -> TelephonyCall | Call:
        """Start a call. The one way to start a call; ``type`` says which kind.

        **``type="agent"``: an agent call.** Pass ``agent_id`` (your supervoice agent) or ``pipe_id``.
        Supervoice dials ``to`` and the agent talks; the agent's ``dispatch_mode`` picks LiveKit or
        the SBC. ``from_`` is optional (the platform picks one of your numbers). ``instructions``
        and ``data`` are passed to the agent. This goes through the agent route and returns a
        :class:`~unpod.models.Call` in its queued state, not call completion; read ``status`` and
        ``call_id``.

        **``type="human"``: a call your own app controls.** No agent: this dials the first party
        through the SBC call API, and you add the second person with :meth:`add_participant`.
        ``from_`` is one of your org's numbers (E.164), else 400 ``from_not_owned``. ``to`` is an
        E.164 number or a SIP URI. Returns a :class:`TelephonyCall` at once with
        ``state="initiated"``, or ``state="queued"`` (and ``queue_position``) when the org's call
        window is full and the call waits its turn; progress (``Ringing``, ``Answered``, ``Hangup``) arrives as events
        at ``status_callback_url``. The call API must be switched on for your organization.
        (``"human_call"``, the attach type's name, is accepted as another name for ``"human"``.)

        ``type`` is optional only so existing callers keep working: left out, an ``agent_id`` or
        ``pipe_id`` makes an agent call and anything else a human call. Pass it always in new code.

        ``role`` and ``metadata`` are your own labels; they come back on this leg's events.
        ``answer_url`` runs your answer-URL app on this leg once it connects. Every URL must be
        public ``https``. Pass the same ``idempotency_key`` when you retry, so the phone is not
        dialed twice.

        Optional leg kwargs are sent only when set:

        - ``record``: ``True`` forces recording; ``False`` hides the recording
          (if the global policy made one) from the API, so there are no recording
          webhooks and ``get_recording`` returns 404; omitted lets the policy decide.
        - ``dial_music``: ``None``, ``""`` or ``"real"`` is the normal ringback,
          ``"none"`` is silence, an https URL is custom audio.
        - ``time_limit``: max call length in seconds, 1..86400 (default 14400).
        - ``sip_headers``: a dict or ``"k=v,k=v"``; each is sent to the carrier
          as ``X-PH-<k>`` (keys ``[A-Za-z0-9-]`` up to 32 chars, values up to 256, max 10).
        - ``fallback_url`` / ``fallback_method``: used when ``answer_url`` fails
          (needs ``answer_url``).
        - ``status_callback_events``: a list or comma string of ``mpc-state-changes``,
          ``participant-state-changes``, ``leg-state-changes``; omitted sends all.
        - ``end_mpc_on_exit``: this participant leaving ends the call (default false).

        A contradiction raises ``ValueError`` before any request: ``type="agent"`` with no
        ``agent_id`` / ``pipe_id``; ``type="human"`` with an agent argument (``agent_id``,
        ``pipe_id``, ``instructions``, ``data``); or an agent call with human-call options
        (``answer_url``, ``record``, ``idempotency_key``, ...). Both kinds raise
        :class:`TelephonyAPIError` for a request the server refuses; branch on its ``code``.
        """
        if not to:
            raise ValueError("to is required")
        # A blank id is no id: trim, so "  " cannot pass for an agent.
        agent_id = (agent_id.strip() if isinstance(agent_id, str) else agent_id) or None
        pipe_id = (pipe_id.strip() if isinstance(pipe_id, str) else pipe_id) or None
        leg_options = {
            "role": role,
            "caller_name": caller_name,
            "friendly_name": friendly_name,
            "ring_timeout": ring_timeout,
            "dial_music": dial_music,
            "status_callback_url": status_callback_url,
            "status_callback_method": status_callback_method,
            "status_callback_format": status_callback_format,
            "recording_callback_url": recording_callback_url,
            "record": record,
            "record_participant_track": record_participant_track,
            "answer_url": answer_url,
            "answer_method": answer_method,
            "metadata": metadata,
            "time_limit": time_limit,
            "sip_headers": sip_headers,
            "fallback_url": fallback_url,
            "fallback_method": fallback_method,
            "status_callback_events": status_callback_events,
            "end_mpc_on_exit": end_mpc_on_exit,
            "idempotency_key": idempotency_key,
        }

        kind = _call_type(type, agent_id, pipe_id, instructions, data)
        if kind == "agent":
            stray = [name for name, value in leg_options.items() if value is not None]
            if stray:
                raise ValueError(
                    f"{', '.join(stray)} apply to a human call, not an agent call "
                    "(drop them, or use type='human')"
                )
            body = _agent_call_body(
                from_,
                to,
                agent_id=agent_id,
                pipe_id=pipe_id,
                instructions=instructions,
                data=data,
            )
            resp = await _call(self._http.post(_AGENT_CALLS, json=body))
            return Call(**unwrap_data(resp))  # type: ignore[arg-type]

        if not from_:
            raise ValueError("from_ is required for a human call")
        body = _leg_body(
            from_,
            to,
            role=role,
            caller_name=caller_name,
            friendly_name=friendly_name,
            ring_timeout=ring_timeout,
            dial_music=dial_music,
            status_callback_url=status_callback_url,
            status_callback_method=status_callback_method,
            status_callback_format=status_callback_format,
            recording_callback_url=recording_callback_url,
            record=record,
            record_participant_track=record_participant_track,
            answer_url=answer_url,
            answer_method=answer_method,
            metadata=metadata,
            time_limit=time_limit,
            sip_headers=sip_headers,
            fallback_url=fallback_url,
            fallback_method=fallback_method,
            status_callback_events=status_callback_events,
            end_mpc_on_exit=end_mpc_on_exit,
        )
        resp = await _call(
            self._http.post(
                _path("create_call"),
                json=body,
                headers=_idempotency_headers(idempotency_key),
            )
        )
        return TelephonyCall(**unwrap_data(resp))

    async def connect(
        self,
        from_: str,
        to: str,
        caller_id: str,
        *,
        ring_timeout: int | None = None,
        to_ring_timeout: int | None = None,
        time_limit: int | None = None,
        wait_url: str | None = None,
        record: bool | None = None,
        recording_callback_url: str | None = None,
        stream_url: str | None = None,
        stream_begin: Literal["from_answer", "to_answer"] | None = None,
        start_playback_to: Literal["from", "to", "both"] | None = None,
        start_playback_url: str | None = None,
        to_failed_playback_url: str | None = None,
        status_callback_url: str | None = None,
        status_callback_method: Literal["POST", "GET"] | None = None,
        status_callback_format: Literal["form", "json"] | None = None,
        status_callback_events: str | Sequence[str] | None = None,
        metadata: dict[str, str] | None = None,
        custom_field: str | None = None,
        caller_name: str | None = None,
        friendly_name: str | None = None,
        idempotency_key: str | None = None,
    ) -> TelephonyCall:
        """Connect two numbers in one call (like Exotel ``Calls/connect``).

        Dials ``from_`` first; when it answers, dials ``to`` with ``caller_id``
        shown to both and bridges them. ``caller_id`` is one of your org's
        numbers (else 400 ``caller_id_not_owned``). Returns one call
        (``state`` ``initiated`` or ``queued``); ``from_`` is its leg
        ``<call_id>-callee``, ``to`` a participant. After the call,
        :meth:`RecordsResource.get` lists both legs.

        Optional kwargs are sent only when set:

        - ``ring_timeout`` (each leg), ``to_ring_timeout`` (the second leg only),
          ``time_limit`` (1..14400 s).
        - ``wait_url``: what ``from_`` hears while ``to`` rings (``"real"``,
          ``"none"`` or an https URL).
        - ``stream_url`` (``wss://``) + ``stream_begin``: a listen-only stream of
          both directions from ``from_answer`` or ``to_answer`` (default);
          needs audio streaming on for the org.
        - ``start_playback_to`` + ``start_playback_url``: played to ``from``,
          ``to`` or ``both`` once they are connected.
        - ``to_failed_playback_url``: played to ``from_`` when ``to`` does not
          answer, before the call ends.
        - ``custom_field``: up to 128 characters, kept as ``metadata["custom_field"]``.
        """
        body: dict[str, Any] = {"from": from_, "to": to, "caller_id": caller_id}
        events = status_callback_events
        if events is not None and not isinstance(events, str):
            events = ",".join(events)
        optional = {
            "ring_timeout": ring_timeout,
            "to_ring_timeout": to_ring_timeout,
            "time_limit": time_limit,
            "wait_url": wait_url,
            "record": record,
            "recording_callback_url": recording_callback_url,
            "stream_url": stream_url,
            "stream_begin": stream_begin,
            "start_playback_to": start_playback_to,
            "start_playback_url": start_playback_url,
            "to_failed_playback_url": to_failed_playback_url,
            "status_callback_url": status_callback_url,
            "status_callback_method": status_callback_method,
            "status_callback_format": status_callback_format,
            "status_callback_events": events,
            "metadata": metadata,
            "custom_field": custom_field,
            "caller_name": caller_name,
            "friendly_name": friendly_name,
        }
        body.update({k: v for k, v in optional.items() if v is not None})
        resp = await _call(
            self._http.post(
                _path("connect_call"),
                json=body,
                headers=_idempotency_headers(idempotency_key),
            )
        )
        return TelephonyCall(**unwrap_data(resp))

    async def list(
        self,
        *,
        page: int | None = None,
        page_size: int | None = None,
        status: Literal["ringing", "talking"] | None = None,
        direction: Literal["inbound", "outbound"] | None = None,
        caller: str | None = None,
        callee: str | None = None,
        number: str | None = None,
        since: str | None = None,
    ) -> CallList:
        """List your org's active calls, one page at a time."""
        params = {
            "page": page,
            "page_size": page_size,
            "status": status,
            "direction": direction,
            "caller": caller,
            "callee": callee,
            "number": number,
            "since": since,
        }
        query = {k: str(v) for k, v in params.items() if v is not None}
        resp = unwrap_data(
            await _call(self._http.get(_path("list_calls"), params=query or None))
        )
        if isinstance(resp, list):
            return CallList(items=[TelephonyCall(**c) for c in resp])
        return CallList(**resp)

    async def get(self, call_id: str) -> TelephonyCall:
        """One call with the state of each leg."""
        resp = await _call(self._http.get(_path("get_call", call_id=call_id)))
        return TelephonyCall(**unwrap_data(resp))

    async def end(self, call_id: str) -> None:
        """End the whole call: every leg hangs up."""
        await _call(self._http.delete(_path("end_call", call_id=call_id)))

    async def hangup(
        self, call_id: str, *, reason: str | None = None, code: int | None = None
    ) -> None:
        """End the call with an optional ``reason`` text and SIP ``code``."""
        body: dict[str, Any] = {}
        if reason is not None:
            body["reason"] = reason
        if code is not None:
            body["code"] = code
        await _call(self._http.post(_path("hangup_call", call_id=call_id), json=body))

    async def add_participant(
        self,
        call_id: str,
        from_: str,
        to: str,
        *,
        role: str | None = None,
        caller_name: str | None = None,
        friendly_name: str | None = None,
        ring_timeout: int | None = None,
        dial_music: str | None = None,
        status_callback_url: str | None = None,
        status_callback_method: Literal["POST", "GET"] | None = None,
        status_callback_format: Literal["form", "json"] | None = None,
        recording_callback_url: str | None = None,
        record: bool | None = None,
        record_participant_track: bool | None = None,
        answer_url: str | None = None,
        answer_method: Literal["POST", "GET"] | None = None,
        metadata: dict[str, str] | None = None,
        time_limit: int | None = None,
        sip_headers: str | Mapping[str, str] | None = None,
        fallback_url: str | None = None,
        fallback_method: Literal["POST", "GET"] | None = None,
        status_callback_events: str | Sequence[str] | None = None,
        end_mpc_on_exit: bool | None = None,
        idempotency_key: str | None = None,
    ) -> Leg:
        """Dial a second person into the call; they are bridged when they answer.

        Takes the same options as :meth:`create`. A call holds two participants.
        For a third, rooms must be on for your org: then more participants are
        dialled (up to the room size) and, once a second one answers, the call
        and its participants move into a room where everyone hears everyone.
        A refused extra participant raises :class:`TelephonyAPIError` with the
        reason in ``code``: 403 ``rooms_disabled`` (rooms are off for your org),
        409 ``stream_active`` (stop the call's stream first) or 409
        ``participant_limit`` (the room is full).

        Optional kwargs are sent only when set:

        - ``record``: ``True`` forces recording; ``False`` hides the recording
          (if the global policy made one) from the API, so there are no recording
          webhooks and ``get_recording`` returns 404; omitted lets the policy decide.
        - ``dial_music``: ``None``, ``""`` or ``"real"`` is the normal ringback,
          ``"none"`` is silence, an https URL is custom audio.
        - ``time_limit``: max call length in seconds, 1..86400 (default 14400).
        - ``sip_headers``: a dict or ``"k=v,k=v"``; each is sent to the carrier
          as ``X-PH-<k>`` (keys ``[A-Za-z0-9-]`` up to 32 chars, values up to 256, max 10).
        - ``fallback_url`` / ``fallback_method``: used when ``answer_url`` fails
          (needs ``answer_url``).
        - ``status_callback_events``: a list or comma string of ``mpc-state-changes``,
          ``participant-state-changes``, ``leg-state-changes``; omitted sends all.
        - ``end_mpc_on_exit``: this participant leaving ends the call (default false).
        """
        body = _leg_body(
            from_,
            to,
            role=role,
            caller_name=caller_name,
            friendly_name=friendly_name,
            ring_timeout=ring_timeout,
            dial_music=dial_music,
            status_callback_url=status_callback_url,
            status_callback_method=status_callback_method,
            status_callback_format=status_callback_format,
            recording_callback_url=recording_callback_url,
            record=record,
            record_participant_track=record_participant_track,
            answer_url=answer_url,
            answer_method=answer_method,
            metadata=metadata,
            time_limit=time_limit,
            sip_headers=sip_headers,
            fallback_url=fallback_url,
            fallback_method=fallback_method,
            status_callback_events=status_callback_events,
            end_mpc_on_exit=end_mpc_on_exit,
        )
        resp = await _call(
            self._http.post(
                _path("add_participant", call_id=call_id),
                json=body,
                headers=_idempotency_headers(idempotency_key),
            )
        )
        return Leg(**unwrap_data(resp))

    async def remove_participant(self, call_id: str, leg_id: str) -> None:
        """Hang up one participant (leg); the rest of the call keeps going."""
        await _call(
            self._http.delete(
                _path("remove_participant", call_id=call_id, leg_id=leg_id)
            )
        )

    async def play_audio(
        self,
        call_id: str,
        *,
        url: str | None = None,
        file: str | None = None,
        leg_id: str | None = None,
        loop: bool | int | None = None,
        length: int | None = None,
        mix: bool | None = None,
        interrupt_on_dtmf: bool | None = None,
    ) -> PlayResult:
        """Play an audio file to one leg, or to every leg when ``leg_id`` is omitted.

        ``url`` is a public https MP3 or WAV. ``file`` (a path on the call
        server) is refused by the hosted API; use ``url``. Returns a
        ``play_id`` you can pass to :meth:`stop_audio`.

        ``loop``: an int ``n`` plays ``n`` times; ``0`` or ``True`` plays until
        stopped. ``length`` stops playback after that many seconds (>= 1).
        ``mix`` (SBC default ``True``): on a REST call's callee leg the file is
        mixed over the bridged audio (peer or streaming bot); elsewhere playback
        replaces the leg's outgoing audio.
        """
        if (url is None) == (file is None):
            raise ValueError("pass exactly one of url= or file=")
        if length is not None and length < 1:
            raise ValueError("length must be at least 1 second")
        if loop is not None and not isinstance(loop, bool) and loop < 0:
            raise ValueError("loop must be >= 0")
        source = (
            {"type": "url", "url": url}
            if url is not None
            else {"type": "file", "path": file}
        )
        body: dict[str, Any] = {"source": source}
        if leg_id is not None:
            body["leg_id"] = leg_id
        if loop is not None:
            body["loop"] = loop
        if length is not None:
            body["length"] = length
        if mix is not None:
            body["mix"] = mix
        if interrupt_on_dtmf is not None:
            body["interrupt_on_dtmf"] = interrupt_on_dtmf
        resp = await _call(
            self._http.post(_path("play_audio", call_id=call_id), json=body)
        )
        return PlayResult(**unwrap_data(resp))

    async def stop_audio(
        self, call_id: str, *, leg_id: str | None = None, play_id: str | None = None
    ) -> None:
        """Stop audio on one leg, or on every leg when ``leg_id`` is omitted."""
        path = _with_query(
            _path("stop_audio", call_id=call_id), {"leg_id": leg_id, "play_id": play_id}
        )
        await _call(self._http.delete(path))

    async def speak(
        self,
        call_id: str,
        text: str,
        *,
        voice: str | None = None,
        language: str | None = None,
        leg_id: str | None = None,
        loop: bool | None = None,
    ) -> PlayResult:
        """Speak ``text`` (max 1000 characters) to one leg or every leg.

        ``voice`` overrides the voice set in the number's inbound config.
        Raises :class:`TelephonyAPIError` 503 ``tts_unavailable`` when
        text-to-speech is not configured.
        """
        if len(text) > 1000:
            raise ValueError("text must be at most 1000 characters")
        body: dict[str, Any] = {"text": text}
        if voice is not None:
            body["voice"] = voice
        if language is not None:
            body["language"] = language
        if leg_id is not None:
            body["leg_id"] = leg_id
        if loop is not None:
            body["loop"] = loop
        resp = await _call(self._http.post(_path("speak", call_id=call_id), json=body))
        return PlayResult(**unwrap_data(resp))

    async def transfer(
        self,
        call_id: str,
        target: str,
        *,
        type: Literal["blind", "attended"] = "blind",
        leg: Literal["caller", "callee"] | None = None,
        leg_id: str | None = None,
    ) -> None:
        """Transfer the call to ``target``.

        ``type="blind"`` hands the call over at once. ``type="attended"`` first
        connects you to the target; finish with :meth:`transfer_complete` or
        :meth:`transfer_cancel`. ``leg`` is the side that is transferred,
        ``"caller"`` or ``"callee"`` (server default: ``"callee"``). ``leg_id``
        is a deprecated alias for ``leg`` with the same two values.
        """
        leg = _caller_or_callee("transfer", leg, leg_id)  # type: ignore[assignment]
        body: dict[str, Any] = {"type": type, "target": target}
        if leg is not None:
            body["leg"] = leg
        await _call(self._http.post(_path("transfer", call_id=call_id), json=body))

    async def transfer_complete(self, call_id: str, consult_leg: str) -> None:
        """Finish an attended transfer: connect the caller to the target."""
        await _call(
            self._http.post(
                _path("transfer_complete", call_id=call_id),
                json={"consult_leg": consult_leg},
            )
        )

    async def transfer_cancel(self, call_id: str, consult_leg: str) -> None:
        """Abort an attended transfer and return to the original call."""
        await _call(
            self._http.post(
                _path("transfer_cancel", call_id=call_id),
                json={"consult_leg": consult_leg},
            )
        )

    async def hold(self, call_id: str, *, leg_id: str | None = None) -> str:
        """Put the caller on hold (re-INVITE ``sendonly``); returns the held leg id.

        Only the caller leg of an inbound call can be held: a call made with
        :meth:`create`, or another leg, answers ``400``. ``Hold`` / ``Unhold``
        events follow on ``status_callback_url``.
        """
        body = {"leg_id": leg_id} if leg_id is not None else {}
        resp = await _call(self._http.post(_path("hold", call_id=call_id), json=body))
        data = unwrap_data(resp)
        return data.get("leg_id", "") if isinstance(data, dict) else ""

    async def unhold(self, call_id: str, *, leg_id: str | None = None) -> str:
        """Take the caller off hold; returns the leg id. Same rules as :meth:`hold`."""
        body = {"leg_id": leg_id} if leg_id is not None else {}
        resp = await _call(self._http.post(_path("unhold", call_id=call_id), json=body))
        data = unwrap_data(resp)
        return data.get("leg_id", "") if isinstance(data, dict) else ""

    async def mute(self, call_id: str, leg: Literal["caller", "callee"]) -> None:
        """Mute ``leg``: it still hears everyone, nobody hears it (the other
        party, a stream bot, added participants, the recording). The leg keeps
        sending silence, so the far end sees no RTP gap. Lasts through hold and
        a warm transfer until :meth:`unmute`.

        ``409`` until the call is answered.
        """
        if leg not in ("caller", "callee"):
            raise ValueError('leg must be "caller" or "callee"')
        await _call(self._http.post(_path("mute", call_id=call_id), json={"leg": leg}))

    async def unmute(self, call_id: str, leg: Literal["caller", "callee"]) -> None:
        """Undo :meth:`mute` for ``leg``."""
        if leg not in ("caller", "callee"):
            raise ValueError('leg must be "caller" or "callee"')
        await _call(
            self._http.post(_path("unmute", call_id=call_id), json={"leg": leg})
        )

    async def send_dtmf(
        self,
        call_id: str,
        digits: str,
        *,
        leg: Literal["caller", "callee"] | None = None,
        leg_id: str | None = None,
    ) -> None:
        """Send keypad tones: ``0-9``, ``A-D``, ``*``, ``#``.

        ``leg`` is the side that hears the tones, ``"caller"`` or ``"callee"``;
        omitted, the server picks it from the call's direction. ``leg_id`` is a
        deprecated alias for ``leg`` and takes the same two values (the server
        does not accept a participant leg id here).
        """
        if not digits or any(d not in "0123456789ABCD*#" for d in digits):
            raise ValueError("digits must match ^[0-9A-D*#]+$")
        leg = _caller_or_callee("send_dtmf", leg, leg_id)  # type: ignore[assignment]
        body: dict[str, Any] = {"digits": digits}
        if leg is not None:
            body["leg"] = leg
        await _call(self._http.post(_path("send_dtmf", call_id=call_id), json=body))

    async def record(self, call_id: str, *, transcribe: bool | None = None) -> None:
        """Start recording the call. Fetch it later with :meth:`get_recording`.

        Starting while already recording succeeds. After :meth:`stop_recording`
        the server answers 409.
        """
        body: dict[str, Any] = {}
        if transcribe is not None:
            body["transcribe"] = transcribe
        await _call(self._http.post(_path("record", call_id=call_id), json=body))

    async def stop_recording(self, call_id: str) -> None:
        """Stop recording for good (204). 409 when not recording or already stopped."""
        await _call(self._http.delete(_path("stop_recording", call_id=call_id)))

    async def pause_recording(self, call_id: str) -> None:
        """Pause the recording (204). 409 when not recording or already paused."""
        await _call(self._http.post(_path("pause_recording", call_id=call_id), json={}))

    async def resume_recording(self, call_id: str) -> None:
        """Resume a paused recording (204). 409 when not paused or stopped."""
        await _call(
            self._http.post(_path("resume_recording", call_id=call_id), json={})
        )

    async def download_recording(
        self, call_id: str, path: str | os.PathLike[str]
    ) -> Path:
        """Stream the recording WAV to ``path`` with the SDK's auth and return it.

        Written to a temp file next to ``path`` and renamed, so a failed download
        leaves no partial file. Raises :class:`TelephonyAPIError` (404 when the
        call was created with ``record=false``; 409 while still being written).
        """
        return await self._download_wav("get_recording", call_id, path)

    async def download_voicemail(
        self, call_id: str, path: str | os.PathLike[str]
    ) -> Path:
        """Stream the call's voicemail WAV to ``path`` and return it.

        Same as :meth:`download_recording`: 404 when the call has no voicemail,
        409 while the call is still in progress.
        """
        return await self._download_wav("get_voicemail", call_id, path)

    async def _download_wav(
        self, route: str, call_id: str, path: str | os.PathLike[str]
    ) -> Path:
        dest = Path(path)
        http = self._http
        client = await http._ensure_client()
        url = http._url(_path(route, call_id=call_id))
        headers = {
            k: v for k, v in http._headers().items() if k.lower() != "content-type"
        }
        fd, tmp_name = tempfile.mkstemp(
            dir=dest.parent, prefix=dest.name + ".", suffix=".part"
        )
        try:
            with os.fdopen(fd, "wb") as out:
                async with client.stream(
                    "GET", url, headers=headers, params={"format": "wav"}
                ) as resp:
                    if resp.status_code >= 400:
                        await resp.aread()
                    try:
                        resp.raise_for_status()
                    except httpx.HTTPStatusError as exc:
                        raise _to_api_error(exc) from exc
                    async for chunk in resp.aiter_bytes():
                        out.write(chunk)
            os.replace(tmp_name, dest)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
        return dest

    async def get_recording(self, call_id: str) -> Recording:
        """The call's recording: one two-channel WAV at ``Recording.url``.

        Raises :class:`TelephonyAPIError` 409 while the recording is still
        being written; retry a little later.
        """
        resp = await _call(self._http.get(_path("get_recording", call_id=call_id)))
        return Recording(**unwrap_data(resp))

    async def get_voicemail(self, call_id: str) -> Voicemail:
        """The voicemail the caller left in an IVR flow (``available`` false when none).

        ``Voicemail.url`` downloads it through the platform API; use
        :meth:`download_voicemail` to save it. Raises :class:`TelephonyAPIError`
        409 while the call is still in progress.
        """
        resp = await _call(self._http.get(_path("get_voicemail", call_id=call_id)))
        return Voicemail(**unwrap_data(resp))

    # ── audio streams (the REST equivalent of the ``stream`` answer action) ──

    async def start_stream(
        self,
        call_id: str,
        service_url: str,
        *,
        bidirectional: bool | None = None,
        audio_track: Literal["inbound", "outbound", "both"] | None = None,
        content_type: str | None = None,
        stream_timeout: int | None = None,
        status_callback_url: str | None = None,
        status_callback_method: Literal["GET", "POST"] | None = None,
        extra_headers: str | Mapping[str, str] | None = None,
        keep_call_alive: bool | None = None,
    ) -> StreamStartResult:
        """Start streaming a live call's audio to ``service_url`` (``ws(s)://``).

        The org needs audio streaming enabled (else 403
        ``audio_stream_disabled``); one stream per call at a time (a second
        start answers 400 "a stream is already active").
        ``content_type`` is e.g. ``"audio/x-mulaw;rate=8000"``,
        ``"audio/x-alaw;rate=8000"`` or ``"audio/x-l16;rate=16000"``.
        ``extra_headers`` (``"k=v,k2=v2"`` or a dict) reach the bot in the
        ``start`` event. Stream lifecycle events go to ``status_callback_url``.
        """
        body = _stream_body(
            service_url,
            bidirectional=bidirectional,
            audio_track=audio_track,
            content_type=content_type,
            stream_timeout=stream_timeout,
            status_callback_url=status_callback_url,
            status_callback_method=status_callback_method,
            extra_headers=extra_headers,
            keep_call_alive=keep_call_alive,
        )
        resp = await _call(
            self._http.post(_path("start_stream", call_id=call_id), json=body)
        )
        return StreamStartResult(**unwrap_data(resp))

    async def list_streams(self, call_id: str) -> list[CallStream]:
        """Every stream the call has had, active and ended."""
        resp = unwrap_data(
            await _call(self._http.get(_path("list_streams", call_id=call_id)))
        )
        items = resp.get("streams", []) if isinstance(resp, dict) else resp
        return [CallStream(**item) for item in items or []]

    async def get_stream(self, call_id: str, stream_id: str) -> CallStream:
        """One stream of the call (404 when unknown)."""
        resp = await _call(
            self._http.get(_path("get_stream", call_id=call_id, stream_id=stream_id))
        )
        return CallStream(**unwrap_data(resp))

    async def stop_stream(self, call_id: str, stream_id: str | None = None) -> None:
        """Stop a stream (204); without ``stream_id`` the call's active one.

        The stream ends with ``StatusReason=api_request``; the call continues.
        400 when there is no active stream.
        """
        if stream_id is None:
            path = _path("stop_streams", call_id=call_id)
        else:
            path = _path("stop_stream", call_id=call_id, stream_id=stream_id)
        await _call(self._http.delete(path))


class InboundResource:
    """``client.telephony.inbound``: what happens when someone calls your number.

    Set an :class:`InboundConfig` (answer URL, fallback, callbacks) for one
    number with :meth:`set_did`, or for every number of a trunk with
    :meth:`set_trunk`. A number's own config wins over its trunk's, field by
    field.
    """

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http

    @staticmethod
    def _body(config: InboundConfig | dict[str, Any]) -> dict[str, Any]:
        if not isinstance(config, InboundConfig):
            config = InboundConfig(**config)
        body = config.model_dump(exclude_none=True)
        if "answer_url" in body and "ivr_flow" in body:
            raise ValueError("set answer_url or ivr_flow, not both")
        return body

    async def set_trunk(
        self, name: str, config: InboundConfig | dict[str, Any]
    ) -> InboundConfig:
        """Set the inbound config for every number on trunk ``name``."""
        resp = await _call(
            self._http.put(
                _path("set_trunk_inbound", name=name), json=self._body(config)
            )
        )
        return InboundConfig(**(unwrap_data(resp) or {}))

    async def get_trunk(self, name: str) -> InboundConfig:
        """The inbound config of trunk ``name``."""
        resp = await _call(self._http.get(_path("get_trunk_inbound", name=name)))
        return InboundConfig(**(unwrap_data(resp) or {}))

    async def set_did(
        self, number: str, config: InboundConfig | dict[str, Any]
    ) -> InboundConfig:
        """Set the inbound config for one E.164 number (overrides its trunk's)."""
        resp = await _call(
            self._http.put(
                _path("set_did_inbound", number=number), json=self._body(config)
            )
        )
        return InboundConfig(**(unwrap_data(resp) or {}))

    async def get_did(self, number: str) -> InboundConfig:
        """The config that applies to one number: its own, merged over its trunk's."""
        resp = await _call(self._http.get(_path("get_did_inbound", number=number)))
        return InboundConfig(**(unwrap_data(resp) or {}))


class WebhookSecret(BaseModel):
    """The org's call-event signing secret.

    ``get`` returns it masked; ``reveal`` returns the current secret in full
    (admin only); ``rotate`` issues a new one and returns it in full.
    """

    model_config = ConfigDict(extra="allow")

    secret: str | None = None
    version: int | None = None
    pushed_to_sbc: bool | None = None


class WebhookSecretResource:
    """``client.telephony.webhook_secret``: the secret that signs call events.

    Pass it to :func:`unpod.telephony.parse_call_event`. Only an org admin can
    reveal or rotate it.
    """

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http

    async def get(self) -> WebhookSecret:
        """The masked secret and its version."""
        resp = await _call(self._http.get(_path("get_webhook_secret")))
        return WebhookSecret(**(unwrap_data(resp) or {}))

    async def reveal(self) -> WebhookSecret:
        """The current full secret and its version (org admin only; 403 otherwise).

        Use it to recover a secret you lost without rotating, which would break
        every other receiver still verifying with the old one. Treat the value as
        a credential: keep it out of logs and source control.
        """
        resp = await _call(self._http.get(_path("reveal_webhook_secret")))
        return WebhookSecret(**(unwrap_data(resp) or {}))

    async def rotate(self) -> WebhookSecret:
        """Issue a new secret version and return it in full.

        The previous version stops working at once, so update every receiver.
        """
        resp = await _call(self._http.post(_path("rotate_webhook_secret"), json={}))
        return WebhookSecret(**(unwrap_data(resp) or {}))


__all__ = [
    "CALL_API_PATHS",
    "CallList",
    "CallsResource",
    "InboundConfig",
    "InboundResource",
    "Leg",
    "PlayResult",
    "Recording",
    "TelephonyAPIError",
    "TelephonyCall",
    "WebhookSecret",
    "WebhookSecretResource",
]
