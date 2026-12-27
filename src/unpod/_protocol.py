"""Protocol frames for Unpod dispatch and bridge communication.

Mirrors the supervoice protocol as standalone Pydantic models
with no external dependency on supervoice.
"""

from __future__ import annotations

import json
from typing import Any, Literal, Union

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Dispatch protocol frames (orchestrator <-> runner)
# ---------------------------------------------------------------------------


class Register(BaseModel):
    """Worker -> Orchestrator: register this worker."""

    type: Literal["register"] = "register"
    worker_id: str
    pool: str
    capabilities: dict


class Registered(BaseModel):
    """Orchestrator -> Worker: registration acknowledged.

    ``transport_ack`` echoes the transport the orchestrator accepted for
    this worker ("dial_out" | "serve"). Absent on pre-v2 orchestrators —
    a dial_out runner treats that absence as "orchestrator too old".
    """

    type: Literal["registered"] = "registered"
    heartbeat_interval_s: int = 30
    transport_ack: str | None = None


class Heartbeat(BaseModel):
    """Worker -> Orchestrator: periodic heartbeat.

    ``worker_id`` (v2) lets a reconnected control socket correlate
    explicitly instead of by socket identity. Optional for back-compat.
    """

    type: Literal["heartbeat"] = "heartbeat"
    active_jobs: int
    worker_id: str | None = None


class Dispatch(BaseModel):
    """Orchestrator -> Worker: dispatch a job."""

    type: Literal["dispatch"] = "dispatch"
    job_id: str
    session_id: str
    room: dict
    voice_profile_id: str
    runner_url: str
    agent_secret: str
    metadata: dict


class DispatchAck(BaseModel):
    """Worker -> Orchestrator: acknowledge a dispatch."""

    type: Literal["dispatch.ack"] = "dispatch.ack"
    job_id: str
    accepted: bool
    reason: str | None = None


class StateChanged(BaseModel):
    """Worker -> Orchestrator: job state transition."""

    type: Literal["state.changed"] = "state.changed"
    job_id: str
    state: str


class JobCompleted(BaseModel):
    """Worker -> Orchestrator: job finished."""

    type: Literal["job.completed"] = "job.completed"
    job_id: str
    final_state: str
    duration_s: float


class JobAssign(BaseModel):
    """Orchestrator -> Runner (v2 dial-out): assign a call; runner dials out."""

    type: Literal["job.assign"] = "job.assign"
    job_id: str
    call_id: str
    agent_id: str
    bridge_url: str
    call_token: str
    # Per-attempt nonce the runner must echo back in its JobAck so the
    # orchestrator resolves the exact attempt's waiter (job_id is constant
    # across failover attempts). Empty from a legacy orchestrator.
    assign_id: str = ""
    deadline_ms: int = 2000
    metadata: dict[str, Any] = Field(default_factory=dict)


class JobAck(BaseModel):
    """Runner -> Orchestrator: accept/reject a job.assign."""

    type: Literal["job.ack"] = "job.ack"
    job_id: str
    # Echoes JobAssign.assign_id (empty if the assign carried none).
    assign_id: str = ""
    accepted: bool
    reason: str | None = None


class JobCancel(BaseModel):
    """Orchestrator -> Runner: abandon an assigned job (media side failed)."""

    type: Literal["job.cancel"] = "job.cancel"
    job_id: str


DispatchFrame = Union[
    Register,
    Registered,
    Heartbeat,
    Dispatch,
    DispatchAck,
    StateChanged,
    JobCompleted,
    JobAssign,
    JobAck,
    JobCancel,
]

_DISPATCH_TYPE_MAP: dict[str, type[BaseModel]] = {
    "register": Register,
    "registered": Registered,
    "heartbeat": Heartbeat,
    "dispatch": Dispatch,
    "dispatch.ack": DispatchAck,
    "state.changed": StateChanged,
    "job.completed": JobCompleted,
    "job.assign": JobAssign,
    "job.ack": JobAck,
    "job.cancel": JobCancel,
}


def parse_dispatch_frame(raw: str) -> DispatchFrame:
    """Parse a JSON string into the appropriate dispatch frame."""
    data = json.loads(raw)
    frame_type = data.get("type")
    cls = _DISPATCH_TYPE_MAP.get(frame_type)  # type: ignore[arg-type]
    if cls is None:
        raise ValueError(f"Unknown dispatch frame type: {frame_type!r}")
    return cls.model_validate(data)  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Bridge protocol (per-call WSS)
# ---------------------------------------------------------------------------

# -- Upstream (bridge -> session) --


class UserTextEvent(BaseModel):
    """User speech-to-text result."""

    # ``extra`` carries per-turn side-channel data (e.g. bridge-detected
    # ``language``); allow it so it survives the wire instead of being dropped.
    model_config = {"extra": "allow"}

    event: Literal["user.text"] = "user.text"
    text: str
    is_final: bool = True


class UserInterruptEvent(BaseModel):
    """User interrupted the agent.

    ``heard_prefix`` is the worker's best-effort estimate of what the caller
    actually HEARD before barging in (sentence-level). When present, the Session
    truncates the brain's last assistant turn to it so the Director's next-turn
    context is honest instead of reasoning over the full generated reply. Both
    fields are additive and optional — an older worker sends neither, and the
    Session falls back to the legacy ``assist()`` nudge.
    """

    event: Literal["user.interrupted"] = "user.interrupted"
    turn_id: int = 0
    heard_prefix: str | None = None


class ErrorEvent(BaseModel):
    """Error from bridge or pipeline."""

    event: Literal["error"] = "error"
    severity: str
    source: str
    code: str
    message: str


class MetricEvent(BaseModel):
    """Pipeline metrics snapshot."""

    model_config = {"extra": "allow"}

    event: Literal["metric"] = "metric"
    ttfa_ms: int | None = None
    asr_p95_ms: int | None = None
    tts_p95_ms: int | None = None
    turns: int = 0
    cost_usd_so_far: float | None = None


class TurnMetricsEvent(BaseModel):
    """Pipeline timing snapshot for one completed turn."""

    event: Literal["turn.metrics"] = "turn.metrics"
    call_id: str = ""
    turn_id: int = 0
    ttfa_ms: float | None = None
    asr_ms: float | None = None
    llm_ttft_ms: float | None = None
    tts_ttfb_ms: float | None = None
    llm_call_count: int = 0
    llm_total_ms: float | None = None
    from_node: str | None = None
    to_node: str | None = None


class StateEvent(BaseModel):
    """Conversation-state transition computed by the media worker.

    The worker is the single authority; ``state`` is one of
    ``idle | listening | thinking | speaking | interrupted``. Mirrors the
    ``metric`` path: the SDK surfaces it via the ``state`` hook. ``extra`` is
    allowed for forward-compatibility (e.g. ``call_id``).
    """

    model_config = {"extra": "allow"}

    event: Literal["state"] = "state"
    state: str = "idle"
    turn_id: int = 0


class TakeBackEvent(BaseModel):
    """Worker -> brain: correct the brain's last reply.

    The worker took back part of what the brain said (for example a guard
    cut a claim), so ``spoken`` is what the caller actually heard and
    ``note`` says why. Sent only to a brain whose hello announced the
    ``take_back`` capability. ``extra`` is allowed for forward-compatibility.
    """

    model_config = {"extra": "allow"}

    event: Literal["take_back"] = "take_back"
    spoken: str = ""
    note: str = ""
    turn_id: int = 0


class GuardBlockedEvent(BaseModel):
    """Worker -> brain: the worker's response guard cut a claim from a turn.

    ``spoken`` is what the caller heard of that turn and ``claims`` the labels
    cut (e.g. ``total``, ``booking``); the cut text itself is never sent.
    ``mismatch``: a backing tool succeeded, only the amount was not one it
    returned. ``answered``: the turn went on to speak the grounded answer.
    ``recover`` asks for one extra model round with no caller turn, whose
    reply carries ``turn_id``. Sent only to a brain whose hello announced the
    ``guard_recovery`` capability. ``extra`` is allowed for
    forward-compatibility.
    """

    model_config = {"extra": "allow"}

    event: Literal["guard.blocked"] = "guard.blocked"
    turn_id: int
    spoken: str = ""
    claims: list[str] = Field(default_factory=list)
    mismatch: bool = False
    answered: bool = False
    recover: bool = False


# -- Downstream (session -> bridge) --


class AgentTextDeltaEvent(BaseModel):
    """Streaming text chunk from agent."""

    event: Literal["agent.text.delta"] = "agent.text.delta"
    text: str
    #: The worker's turn this text answers; 0 means its current turn.
    turn_id: int = 0


class AgentTextEndEvent(BaseModel):
    """End of agent text stream."""

    event: Literal["agent.text.end"] = "agent.text.end"
    #: The worker's turn that ended; 0 means its current turn.
    turn_id: int = 0


class AgentSayVerb(BaseModel):
    """Command: speak this text immediately."""

    event: Literal["agent.say"] = "agent.say"
    text: str


class AgentTransferVerb(BaseModel):
    """Command: transfer the call.

    ``announcement`` is spoken (in-room) before the agent leaves on a warm
    transfer; ignored for cold. The worker validates ``target`` before
    dialing (the brain chooses it, so it is prompt-injectable and must not
    self-police), but the destination allowlist is opt-in: it applies to
    ``number`` targets only, and only when the pipe config sets
    ``transfer_allowed_numbers`` or ``transfer_allowed_prefixes``.
    """

    event: Literal["agent.transfer"] = "agent.transfer"
    transfer_type: Literal["number", "agent", "human"] = "number"
    target: str
    mode: Literal["cold", "warm"] = "cold"
    announcement: str = ""
    #: Further targets to try, in order, when ``target`` cannot be reached.
    #: The WORKER walks this list: ``Session.transfer`` returns as soon as the
    #: verb is queued, so a caller-side loop would dial every number at once and
    #: never learn which one answered. The worker re-checks the destination
    #: policy for every entry.
    fallback_targets: list[str] = Field(default_factory=list)


class AgentEndCallVerb(BaseModel):
    """Command: end the call."""

    event: Literal["agent.end_call"] = "agent.end_call"
    reason: str


class AgentDispatchVerb(BaseModel):
    """Command: dispatch to another agent."""

    event: Literal["agent.dispatch"] = "agent.dispatch"
    agent_id: str
    metadata: dict = Field(default_factory=dict)


class AgentAddParticipantVerb(BaseModel):
    """Command: add a participant to the call."""

    event: Literal["agent.add_participant"] = "agent.add_participant"
    participant_type: str
    config: dict


class AgentRemoveParticipantVerb(BaseModel):
    """Command: remove a participant from the call."""

    event: Literal["agent.remove_participant"] = "agent.remove_participant"
    participant_id: str


class AgentMergeVerb(BaseModel):
    """Command: merge another session into this call."""

    event: Literal["agent.merge"] = "agent.merge"
    source_session_id: str


class ToolLogVerb(BaseModel):
    """Brain -> worker: the before-call tool log, sent once after hello."""

    event: Literal["tool_log"] = "tool_log"
    entries: list[dict[str, Any]] = Field(default_factory=list)


class JobResultVerb(BaseModel):
    """Brain -> job bridge: the result of a non-call job (eval, text)."""

    event: Literal["job.result"] = "job.result"
    payload: dict[str, Any] = Field(default_factory=dict)


# -- Handshake --


class HelloEvent(BaseModel):
    """Session -> Bridge: protocol negotiation."""

    event: Literal["hello"] = "hello"
    protocol_version: int
    supported_events: list[str] = Field(default_factory=list)
    supported_verbs: list[str] = Field(default_factory=list)
    #: Optional features this brain handles (e.g. ``guard_recovery``,
    #: ``take_back``). Empty from an older SDK.
    capabilities: list[str] = Field(default_factory=list)


class HelloAckEvent(BaseModel):
    """Bridge -> Session: negotiation acknowledgement."""

    event: Literal["hello.ack"] = "hello.ack"
    protocol_version: int
    negotiated_events: list[str] = Field(default_factory=list)
    negotiated_verbs: list[str] = Field(default_factory=list)
    call_id: str
    session_id: str
    job_id: str
    room_id: str


class CallStartedEvent(BaseModel):
    """Bridge -> Session: a call has started; carries call metadata.

    Sent by the media agent after hello/hello.ack so the runner can
    build a CallContext for the per-call entrypoint.
    """

    event: Literal["call.started"] = "call.started"
    session_id: str
    job_id: str
    room_id: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    voice_profile_id: str | None = None
    # v2: the CALL's agent identity (from the dispatch), so a multi-tenant
    # runner serves the right agent instead of assuming its own.
    agent_id: str | None = None


BridgeEvent = Union[
    UserTextEvent,
    UserInterruptEvent,
    ErrorEvent,
    MetricEvent,
    TurnMetricsEvent,
    StateEvent,
    TakeBackEvent,
    GuardBlockedEvent,
    AgentTextDeltaEvent,
    AgentTextEndEvent,
    AgentSayVerb,
    AgentTransferVerb,
    AgentEndCallVerb,
    AgentDispatchVerb,
    AgentAddParticipantVerb,
    AgentRemoveParticipantVerb,
    AgentMergeVerb,
    ToolLogVerb,
    JobResultVerb,
    HelloEvent,
    HelloAckEvent,
    CallStartedEvent,
]

_BRIDGE_EVENT_MAP: dict[str, type[BaseModel]] = {
    "user.text": UserTextEvent,
    "user.interrupted": UserInterruptEvent,
    "error": ErrorEvent,
    "metric": MetricEvent,
    "turn.metrics": TurnMetricsEvent,
    "state": StateEvent,
    "take_back": TakeBackEvent,
    "guard.blocked": GuardBlockedEvent,
    "agent.text.delta": AgentTextDeltaEvent,
    "agent.text.end": AgentTextEndEvent,
    "agent.say": AgentSayVerb,
    "agent.transfer": AgentTransferVerb,
    "agent.end_call": AgentEndCallVerb,
    "agent.dispatch": AgentDispatchVerb,
    "agent.add_participant": AgentAddParticipantVerb,
    "agent.remove_participant": AgentRemoveParticipantVerb,
    "agent.merge": AgentMergeVerb,
    "tool_log": ToolLogVerb,
    "job.result": JobResultVerb,
    "hello": HelloEvent,
    "hello.ack": HelloAckEvent,
    "call.started": CallStartedEvent,
}


def parse_bridge_event(raw: str) -> BridgeEvent:
    """Parse a JSON string into the appropriate bridge event."""
    data = json.loads(raw)
    event_type = data.get("event")
    cls = _BRIDGE_EVENT_MAP.get(event_type)  # type: ignore[arg-type]
    if cls is None:
        raise ValueError(f"Unknown bridge event type: {event_type!r}")
    return cls.model_validate(data)  # type: ignore[return-value]
