"""Voice agents: ``client.agents.*``.

One creation call, four brain sources. A developer holding nothing but a
prompt — or a playbook id — can place a call without first standing up and
publishing an agent runner::

    from unpod import Client, Playbook, Prompt, Endpoint, Runner

    client = Client()

    client.agents.voice.create(                    # managed: deploy nothing
        agent_id="gamestop-support",
        name="Gamestop Support",
        voice_profile="hindi-female-warm-hd",
        brain=Playbook("PB_abc123"),
    )
    client.agents.voice.add(                       # same brain, second language
        "gamestop-support", voice_profile="en-female-warm-hd")

    client.agents.numbers.attach("gamestop-support", "+9180…")

The brain is ONE parameter carrying a typed object, not four mutually
exclusive keyword arguments. Passing two sources is unrepresentable, so there
is no precedence rule to document, no validation error to write, and no way
for the wrong agent to reach production because someone set two fields.

An agent is a group of rows sharing one ``agent_id``, one per voice. The brain
belongs to the agent, so editing it reaches every voice.
"""

from __future__ import annotations

import warnings
from enum import StrEnum
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from unpod.management._http import AsyncHTTPClient, unwrap_data

_BASE = "/api/v2/platform/speech/v1/agents"


class BackgroundSound(StrEnum):
    """Ambience mixed under the agent's speech for the whole call.

    A ``StrEnum``, so the plain strings keep working and the four rooms the
    platform actually ships are discoverable. The server refuses anything else
    rather than substituting a default: a typo plays silence, which is
    noticeable, instead of confidently the wrong room.
    """

    office = "office"
    city = "city"
    forest = "forest"
    crowded_room = "crowded_room"
    none = "none"


class ThinkingSound(StrEnum):
    """A short clip played while the agent works out its reply.

    Starts when the caller's turn reaches the agent's brain and stops the
    moment the agent starts speaking (a spoken filler counts), so it covers
    the silence of a slow reply. One clip per turn, picked at random from the
    preset, played once. Layered OVER the ambience, never instead of it, and
    independent of it: a thinking sound with no ambience is a valid choice.

    Off by default: an agent that names none plays nothing. ``none`` is the
    explicit off value (use it to switch a set preset off again). A
    ``StrEnum``, so the plain strings keep working; the server refuses any
    other name.
    """

    keyboard_typing = "keyboard_typing"
    realistic_office = "realistic_office"
    busy_call_center = "busy_call_center"
    none = "none"


class NoiseCancellation(StrEnum):
    """Which inbound noise canceller runs on this agent's calls.

    Cleans the CALLER's audio before it reaches STT, so it changes what the
    agent hears, never what it says. A ``StrEnum``, so plain strings keep
    working.

    ``hush`` and ``rnnoise`` run inside the media pipeline and work on any
    transport; ``bvc`` / ``bvc_telephony`` are LiveKit Cloud's own canceller and
    apply at the room layer instead. ``none`` runs none at all.

    Omitting the field is NOT the same as ``none``: unset leaves the
    deployment's own default in charge, while ``none`` is this agent asking for
    raw audio. A backend whose model or licence is missing on the server
    degrades to no filtering rather than failing the call, so a value accepted
    here is not by itself proof the model loaded — the worker logs which one it
    resolved.
    """

    rnnoise = "rnnoise"
    hush = "hush"
    aic = "aic"
    krisp = "krisp"
    bvc = "bvc"
    bvc_telephony = "bvc-telephony"
    none = "none"


#: Level bounds for that bed — a GAIN, not a percentage. Checked here so a
#: slider sending 30 fails at the call site rather than on a round trip.
VOLUME_MIN = 0.0
VOLUME_MAX = 1.0


def check_background_volume(value: float | None) -> float | None:
    """*value* if it is a usable level, else raise. ``None`` passes through.

    Public because the two management resources that also take a level
    (``client.agent.voice.create``, ``client.pipes.create``) import it — one
    range, checked identically wherever a level is accepted.

    ``None`` means "the platform default" (a bed plays at the server's own
    level), NOT silence, and not "unchanged" — for that, omit the argument.
    """
    if value is None:
        return None
    level = float(value)
    if not VOLUME_MIN <= level <= VOLUME_MAX:
        raise ValueError(
            f"background_sound_volume must be between {VOLUME_MIN} and "
            f"{VOLUME_MAX} (a gain, not a percentage); got {value!r}"
        )
    return level


def check_thinking_volume(value: float | None) -> float | None:
    """*value* if it is a usable thinking-sound level, else raise.

    Same 0.0-1.0 gain as the ambience level. ``None`` means the platform's
    default level (which plays the clip clearly over the default ambience),
    not silence.
    """
    if value is None:
        return None
    level = float(value)
    if not VOLUME_MIN <= level <= VOLUME_MAX:
        raise ValueError(
            f"thinking_sound_volume must be between {VOLUME_MIN} and "
            f"{VOLUME_MAX} (a gain, not a percentage); got {value!r}"
        )
    return level


class HandoverTool(BaseModel):
    """Escalation to a human.

    ``numbers`` is an ORDERED fallback list: the worker dials the first, and on
    a failure walks to the next. There is no concurrency pool, so two calls
    escalating at once can reach the same person.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    numbers: list[str] = Field(default_factory=list)


class VoicemailTool(BaseModel):
    """The line left on an answering machine before hanging up.

    The tool itself cannot be disabled — a call parked on a voicemail box holds
    a concurrency slot and bills the whole box timeout. Only the wording is
    configurable; unset uses the platform default.
    """

    model_config = ConfigDict(extra="forbid")

    message: str | None = None


class ToolsConfig(BaseModel):
    """Per-agent platform-tool config.

    ``end_call`` and ``voicemail_detector`` are always enabled and are therefore
    not representable here as disabled — by design, not omission.

    ``extra="forbid"`` is the opposite choice from :class:`Agent` on purpose: a
    typo in a REQUEST should fail at the call site, while an unknown field in a
    RESPONSE must never break an older SDK.

    Reachability, which surprises everyone once: a platform tool runs when a
    playbook checkpoint it is attached to is entered. The playbook must declare
    it (``type: python``, matching ``id``) and reference it from an ``on_enter``.
    Enabling a tool here decides whether the implementation exists behind that
    id — it does not, on its own, make the agent use it. Playbook brains only:
    prompt and endpoint brains have no checkpoints.
    """

    model_config = ConfigDict(extra="forbid")

    handover: HandoverTool | None = None
    voicemail: VoicemailTool | None = None

    def as_body(self) -> dict[str, Any]:
        """Only the sections actually set, so a PATCH never blanks a sibling."""
        body: dict[str, Any] = {}
        if self.handover is not None:
            body["handover"] = self.handover.model_dump()
        if self.voicemail is not None:
            body["voicemail"] = self.voicemail.model_dump()
        return body


def _tools_body(tools: "ToolsConfig | dict[str, Any] | None") -> dict[str, Any] | None:
    """Normalise the ``tools=`` argument to a request body."""
    if tools is None:
        return None
    if isinstance(tools, ToolsConfig):
        return tools.as_body()
    return dict(tools)


# ── the brain union ──────────────────────────────────────────────────────────


class Brain(BaseModel):
    """Base for the four brain sources. Not instantiated directly."""

    model_config = ConfigDict(extra="forbid")

    type: str
    ref: str | None = None
    cfg: dict[str, Any] | None = None

    def as_body(self) -> dict[str, Any]:
        body: dict[str, Any] = {"type": self.type}
        if self.ref is not None:
            body["ref"] = self.ref
        if self.cfg is not None:
            body["cfg"] = self.cfg
        return body


class Playbook(Brain):
    """A published playbook, by id. A live reference, not a snapshot.

    Editing the playbook changes the agent on the next call.
    """

    type: str = "playbook"

    def __init__(self, playbook_id: str, **kw: Any) -> None:
        super().__init__(ref=playbook_id, **kw)


class Prompt(Brain):
    """A bare prompt. Runs as a one-node playbook; you deploy nothing."""

    type: str = "prompt"

    def __init__(self, text: str, **kw: Any) -> None:
        super().__init__(ref=text, **kw)


class Runner(Brain):
    """Your own agent worker, registered under this agent's id.

    ``agent_id`` is optional: a runner normally registers under the agent's own
    id. Pass one only when agent ``sales-bot`` is served by a runner registered
    as ``my-brain-v2``.
    """

    type: str = "runner"

    def __init__(self, agent_id: str | None = None, **kw: Any) -> None:
        super().__init__(ref=agent_id, **kw)


class Endpoint(Brain):
    """A remote OpenAI-compatible chat-completions URL that we call.

    ``api_key`` is stored on the agent and redacted on every read path; it is
    never echoed back by the API.
    """

    type: str = "endpoint"

    def __init__(
        self,
        url: str,
        *,
        model: str | None = None,
        api_key: str | None = None,
        headers: dict[str, str] | None = None,
        query: dict[str, str] | None = None,
        extra_body: dict[str, Any] | None = None,
        timeout_s: float | None = None,
        max_retries: int | None = None,
        **kw: Any,
    ) -> None:
        cfg = {
            k: v
            for k, v in {
                "model": model,
                "api_key": api_key,
                "headers": headers,
                "query": query,
                "extra_body": extra_body,
                "timeout_s": timeout_s,
                "max_retries": max_retries,
            }.items()
            if v is not None
        }
        super().__init__(ref=url, cfg=cfg or None, **kw)


# ── responses ────────────────────────────────────────────────────────────────


class AgentVoice(BaseModel):
    """One voice of an agent."""

    model_config = ConfigDict(extra="allow")

    agent_id: str
    voice_profile_id: str | None = None
    # The profile's display name, joined server-side. ``name`` below is the
    # AGENT's name — the two are unrelated and were easy to confuse when only
    # the opaque id came back.
    voice_profile_name: str | None = None
    name: str = ""
    brain: dict[str, Any] = Field(default_factory=dict)
    brain_execution: str = "bridge"
    is_default: bool = False
    #: The domain dictionary this voice speaks with (``client.domain_dictionaries``),
    #: or None. This is the tag the runtime resolves — an agent created without
    #: one applies no dictionary, whatever dictionaries exist in the project.
    domain: str | None = None
    #: Which inbound noise canceller this agent's calls run. ``None`` means the
    #: deployment's own default, not "no cancellation".
    noise_cancellation: str | None = None
    #: Ambience under the agent's speech: which room, whether it plays, and how
    #: loud. ``background_sound_volume`` of None means the platform's own
    #: default level, not silence — ambience is switched off with
    #: ``background_sound_enabled``.
    background_sound: str | None = None
    background_sound_enabled: bool = True
    background_sound_volume: float | None = None
    #: Clip played while the agent thinks (:class:`ThinkingSound`). None means
    #: no thinking sound; ``thinking_sound_volume`` of None means the
    #: platform's default level.
    thinking_sound: str | None = None
    thinking_sound_volume: float | None = None
    tools: dict[str, Any] = Field(default_factory=dict)


class Agent(BaseModel):
    """An agent: its brain, and every voice it speaks with."""

    model_config = ConfigDict(extra="allow")

    agent_id: str
    name: str = ""
    brain: dict[str, Any] = Field(default_factory=dict)
    brain_execution: str = "bridge"
    voices: list[AgentVoice] = Field(default_factory=list)
    background_sound: str | None = None
    background_sound_enabled: bool = True
    background_sound_volume: float | None = None
    thinking_sound: str | None = None
    thinking_sound_volume: float | None = None
    #: Which inbound noise canceller this agent's calls run. ``None`` means the
    #: deployment's own default, not "no cancellation".
    noise_cancellation: str | None = None
    cache_mode: str | None = None
    tools: dict[str, Any] = Field(default_factory=dict)


# ── resources ────────────────────────────────────────────────────────────────


class AgentVoiceResource:
    """``client.agents.voice`` — create an agent and manage its voices."""

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http

    async def create(
        self,
        agent_id: str,
        *,
        brain: Brain,
        name: str | None = None,
        voice_profile: str | None = None,
        greeting: str | None = None,
        recording: bool = False,
        max_call_duration_s: int = 3600,
        max_concurrent: int = 1,
        brain_execution: str | None = None,
        domain: str | None = None,
        background_sound: BackgroundSound | str | None = None,
        background_sound_enabled: bool | None = None,
        background_sound_volume: float | None = None,
        thinking_sound: ThinkingSound | str | None = None,
        thinking_sound_volume: float | None = None,
        noise_cancellation: NoiseCancellation | str | None = None,
        tools: ToolsConfig | dict[str, Any] | None = None,
    ) -> AgentVoice:
        """Create an agent with its first voice.

        ``domain`` names the dictionary this agent speaks with — author it with
        ``client.domain_dictionaries.upsert()``, or use a bundled seed
        (``banking``, ``real_estate``, ``hospital``) which needs no rows of your
        own. The tag is stamped on the agent row, which is what the call path
        resolves; a voice added later inherits it.

        ``noise_cancellation`` picks the canceller that cleans the CALLER's
        audio before it reaches STT (:class:`NoiseCancellation`). Omit it to
        leave the deployment's default in charge — that is not the same as
        ``"none"``, which asks for no cancellation on this agent.

        ``background_sound`` picks the room the caller hears behind the agent
        (:class:`BackgroundSound`); ``background_sound_volume`` is its gain,
        0.0-1.0, defaulting to the platform's level when omitted. The two are
        separate from ``background_sound_enabled`` on purpose: switching
        ambience off keeps the chosen room, so turning it back on needs no
        second decision, and a volume of 0.0 is a SILENT bed rather than the
        off switch.

        ``thinking_sound`` plays a short clip while the agent works out its
        reply (:class:`ThinkingSound`), stopping as soon as it speaks.
        Omitted means none. ``thinking_sound_volume`` is its gain, 0.0-1.0,
        defaulting to the platform's level, which sits clearly above the
        default ambience.
        """
        body: dict[str, Any] = {
            "agent_id": agent_id,
            "name": name or agent_id,
            "brain": brain.as_body(),
            "recording": recording,
            "max_call_duration_s": max_call_duration_s,
            "max_concurrent": max_concurrent,
        }
        for key, value in (
            ("voice_profile", voice_profile),
            ("greeting", greeting),
            ("brain_execution", brain_execution),
            ("domain", domain),
            # Sent only when named. An omitted level means the platform's
            # default, and pinning today's number into the request would keep
            # this agent on it after the default moves.
            ("background_sound", background_sound),
            ("background_sound_enabled", background_sound_enabled),
            (
                "background_sound_volume",
                check_background_volume(background_sound_volume),
            ),
            ("thinking_sound", thinking_sound),
            ("thinking_sound_volume", check_thinking_volume(thinking_sound_volume)),
            ("noise_cancellation", noise_cancellation),
            ("tools", _tools_body(tools)),
        ):
            if value is not None:
                body[key] = value
        return AgentVoice(**unwrap_data(await self._http.post(_BASE, json=body)))

    async def add(
        self, agent_id: str, *, voice_profile: str, greeting: str | None = None
    ) -> AgentVoice:
        """Add a voice. It inherits the agent's brain unchanged."""
        body: dict[str, Any] = {"voice_profile": voice_profile}
        if greeting is not None:
            body["greeting"] = greeting
        resp = await self._http.post(f"{_BASE}/{agent_id}/voices", json=body)
        return AgentVoice(**unwrap_data(resp))

    async def update(
        self,
        agent_id: str,
        voice_profile_id: str,
        *,
        greeting: str | None = None,
        make_default: bool | None = None,
    ) -> AgentVoice:
        """Edit ONE voice of an agent.

        Only what genuinely differs between voices. Everything else — brain,
        ambience, noise cancellation, limits — is group-wide, so use
        :meth:`AgentsNamespace.update`; setting it here would be reverted by the
        next group update.

        Without this a greeting could only be changed by removing the voice and
        adding it back, which mints a NEW ``pipe_id`` — and every session, call
        and number back-reference keyed on the old one stops joining. An edit
        should not cost the agent its history.

        ``make_default=True`` makes this the voice the resolver picks. There is
        no ``False``: a group must always have exactly one default, so unseating
        a voice means seating a different one, not clearing the flag.
        """
        body: dict[str, Any] = {}
        if greeting is not None:
            body["greeting"] = greeting
        if make_default:
            body["is_default"] = True
        resp = await self._http.patch(
            f"{_BASE}/{agent_id}/voices/{voice_profile_id}", json=body
        )
        return AgentVoice(**unwrap_data(resp))

    async def remove(self, agent_id: str, voice_profile_id: str) -> None:
        """Remove one voice. The agent keeps the rest."""
        await self._http.delete(f"{_BASE}/{agent_id}/voices/{voice_profile_id}")


class AgentNumbersResource:
    """``client.agents.numbers`` — reach."""

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http

    async def attach(
        self,
        agent_id: str,
        number: str,
        *,
        number_id: str | None = None,
        inbound_trunk_id: str | None = None,
        outbound_trunk_id: str | None = None,
    ) -> dict[str, Any]:
        """Attach an E.164 number directly to an sv_agents agent.

        This intentionally calls Supervoice's speech management plane rather
        than backend-core's separate telephony agent registry. Supervoice
        validates ``agent_id`` in ``sv_agents`` and upserts ``sv_numbers``.

        ``number_id`` is the upstream (postgres) id. Supervoice matches an
        EXISTING row by the E.164 in the body, so omitting it works for any
        number already synced — but on the upsert branch the path id is stored
        as ``unpod_number_id``, the cross-plane back-reference. Passing the
        real id there keeps that reference meaningful instead of recording a
        phone number as a database id.

        Deprecated: use ``client.telephony.attach(number, type="agent", agent_id=...)``.
        This method posts to the same route as ``client.numbers.attach`` (backend-core's
        telephony attach does the work). ``inbound_trunk_id`` and ``outbound_trunk_id`` are
        ignored by the backend. It keeps working unchanged.
        """
        warnings.warn(
            "client.agents.numbers.attach is deprecated; use "
            "client.telephony.attach(number, type='agent', agent_id=...). It keeps working for now.",
            DeprecationWarning,
            stacklevel=2,
        )
        body: dict[str, Any] = {"number": number, "agent_id": agent_id}
        if inbound_trunk_id is not None:
            body["inbound_trunk_id"] = inbound_trunk_id
        if outbound_trunk_id is not None:
            body["outbound_trunk_id"] = outbound_trunk_id
        resp = await self._http.post(
            f"/api/v2/platform/speech/v1/numbers/{number_id or number}/attach",
            json=body,
        )
        return unwrap_data(resp)

    async def detach(self, number_id: str) -> dict[str, Any]:
        """Release a number from whatever agent holds it.

        DELETE on ``/attach``, not POST on ``/detach``: the platform models
        detaching as removing the attachment, and no ``/detach`` route exists.

        Deprecated: use ``client.telephony.detach(number)``. It keeps working unchanged.
        """
        warnings.warn(
            "client.agents.numbers.detach is deprecated; use client.telephony.detach(number). "
            "It keeps working for now.",
            DeprecationWarning,
            stacklevel=2,
        )
        resp = await self._http.delete_with_response(
            f"/api/v2/platform/speech/v1/numbers/{number_id}/attach"
        )
        return unwrap_data(resp)


class AgentToolsResource:
    """``client.agents.tools`` — read and modify one agent's tool config.

    Implemented over GET + PUT of the agent itself. There is no
    ``/agents/{id}/tools`` endpoint, and there must not be one: the Django
    speech proxy enumerates agent routes explicitly and its passthrough
    excludes ``agents``, so a sub-route would 404 through the proxy while
    working against supervoice directly. The proxy has already been bitten by
    this once, for call analytics.
    """

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http

    async def get(self, agent_id: str) -> ToolsConfig:
        """This agent's tool config, typed."""
        resp = unwrap_data(await self._http.get(f"{_BASE}/{agent_id}"))
        raw = (resp or {}).get("tools") or {}
        # The stored config holds more than these sections (attached tools,
        # handover ``mode``); the strict request models would refuse it.
        return ToolsConfig(
            **{
                name: {
                    k: v
                    for k, v in (raw.get(name) or {}).items()
                    if k in model.model_fields
                }
                for name, model in (
                    ("handover", HandoverTool),
                    ("voicemail", VoicemailTool),
                )
                if raw.get(name) is not None
            }
        )

    async def set(
        self,
        agent_id: str,
        *,
        handover: HandoverTool | None = None,
        voicemail: VoicemailTool | None = None,
    ) -> Agent:
        """Change the given sections, leaving the rest as they are.

        Read-modify-write, and a MERGE rather than a replace: setting
        ``voicemail`` must not silently wipe a configured ``handover``.
        """
        resp = unwrap_data(await self._http.get(f"{_BASE}/{agent_id}"))
        merged: dict[str, Any] = dict((resp or {}).get("tools") or {})
        # A section given replaces its typed fields and keeps the ones the
        # models do not declare, such as handover ``mode``.
        if handover is not None:
            merged["handover"] = {
                **(merged.get("handover") or {}),
                **handover.model_dump(),
            }
        if voicemail is not None:
            merged["voicemail"] = {
                **(merged.get("voicemail") or {}),
                **voicemail.model_dump(),
            }
        put = await self._http.put(f"{_BASE}/{agent_id}", json={"tools": merged})
        return Agent(**unwrap_data(put))


class AgentsNamespace:
    """``client.agents`` — configure, voice, and reach an agent.

    Three verbs replacing the old five-concern publish: the playbook says the
    content is ready, ``agents.voice`` says it can speak, ``agents.numbers``
    says it can be reached.
    """

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http
        self.voice = AgentVoiceResource(http)
        self.tools = AgentToolsResource(http)
        self.numbers = AgentNumbersResource(http)

    async def create(self, agent_id: str, *, brain: Brain, **kwargs: Any) -> AgentVoice:
        """Backward-compatible alias for ``client.agents.voice.create``.

        Older SDK examples used ``client.agents.create``. Keep that spelling
        while routing through the typed brain serializer, so Brain objects
        never leak into the JSON encoder.
        """
        return await self.voice.create(agent_id, brain=brain, **kwargs)

    async def list(self) -> list[Agent]:
        """Every agent in the project, each with all its voices."""
        return [Agent(**item) for item in unwrap_data(await self._http.get(_BASE))]

    async def get(self, agent_id: str) -> Agent:
        """One agent: its brain, and every voice it speaks with."""
        return Agent(**unwrap_data(await self._http.get(f"{_BASE}/{agent_id}")))

    async def update(
        self,
        agent_id: str,
        *,
        brain: Brain | None = None,
        name: str | None = None,
        greeting: str | None = None,
        brain_execution: str | None = None,
        domain: str | None = None,
        background_sound: BackgroundSound | str | None = None,
        background_sound_enabled: bool | None = None,
        background_sound_volume: float | None = None,
        thinking_sound: ThinkingSound | str | None = None,
        thinking_sound_volume: float | None = None,
        noise_cancellation: NoiseCancellation | str | None = None,
        cache_mode: str | None = None,
        first_speaker: str | None = None,
        recording: bool | None = None,
        max_call_duration_s: int | None = None,
        max_concurrent: int | None = None,
        llm_model: str | None = None,
        mute_until_first_bot_complete: bool | None = None,
        tools: ToolsConfig | dict[str, Any] | None = None,
        number: str | None = None,
        **fields: Any,
    ) -> Agent:
        """Update the agent. A brain change reaches every voice.

        ``number`` moves that number (id or E.164) to this agent — attaching it
        first when it is free in your organization. Only your organization's
        numbers. The agent edit is applied first and is NOT rolled back if the
        number step then fails.

        ``domain`` retags which dictionary the agent speaks with and reaches
        every voice; pass ``""`` to detach it from its dictionary entirely.
        Omitting it leaves the current tag alone.

        The three ``background_sound*`` arguments change the ambience the same
        way: omitted means unchanged. There is no way to send the LEVEL back to
        the platform default once set — write the level you want. ``0.0`` is a
        silent bed, not the off switch; that is
        ``background_sound_enabled=False``, which keeps the chosen room.

        ``thinking_sound`` / ``thinking_sound_volume`` work the same way:
        omitted means unchanged. Pass ``ThinkingSound.none`` to switch a
        thinking sound off.

        ``cache_mode`` turns the response cache on for THIS agent only —
        ``"active"`` serves cached replies, ``"shadow"`` measures without
        serving, ``"off"`` disables it. Omitted leaves the agent deferring to
        the deployment's ``CACHE_MODE`` env, which is a fleet-wide switch: this
        field is what lets one agent run the cache while the pool does not.

        ``noise_cancellation`` behaves the same: omitted means unchanged. Once
        set there is no way back to the deployment default through this call —
        name the backend you want, or ``"none"`` for no cancellation at all.

        ``llm_model`` pins the model this agent's brain runs on, as a resolver
        URI — ``"openai/gpt-4.1-mini"``, ``"vllm/<model>@<api_base>"``. Unset
        (the default) leaves the worker's own ``LLM_MODEL`` in charge, so the
        agent follows the deployment. A BARE model name is rejected downstream:
        the provider prefix is what routes the call.

        ``mute_until_first_bot_complete`` holds the caller's audio until the
        agent's first reply has finished. On by default, because a caller's
        "hello" over the greeting was otherwise transcribed as a turn. Pass
        ``False`` for an agent that must accept barge-in from the first word.

        ``tools`` is the raw per-agent tool config. Prefer
        ``client.tools.attach()`` for enabling a tool or connecting one of your
        own — this is the way to reach settings those verbs do not cover, such
        as ``{"handover": {"numbers": [...], "mode": "warm"}}``.
        """
        body: dict[str, Any] = dict(fields)
        if brain is not None:
            body["brain"] = brain.as_body()
        for key, value in (
            ("name", name),
            ("greeting", greeting),
            ("brain_execution", brain_execution),
            ("domain", domain),
            ("background_sound", background_sound),
            ("background_sound_enabled", background_sound_enabled),
            (
                "background_sound_volume",
                check_background_volume(background_sound_volume),
            ),
            ("thinking_sound", thinking_sound),
            ("thinking_sound_volume", check_thinking_volume(thinking_sound_volume)),
            ("noise_cancellation", noise_cancellation),
            ("cache_mode", cache_mode),
            ("first_speaker", first_speaker),
            ("recording", recording),
            ("max_call_duration_s", max_call_duration_s),
            ("max_concurrent", max_concurrent),
            ("llm_model", llm_model),
            ("mute_until_first_bot_complete", mute_until_first_bot_complete),
            ("tools", _tools_body(tools)),
        ):
            if value is not None:
                body[key] = value
        if body:
            resp = await self._http.put(f"{_BASE}/{agent_id}", json=body)
        else:
            resp = await self._http.get(f"{_BASE}/{agent_id}")
        if number is not None:
            await self._move_number(number, agent_id)
            # The response above predates the move; read the agent back so
            # the returned ``number`` is the one it now answers on.
            resp = await self._http.get(f"{_BASE}/{agent_id}")
        return Agent(**unwrap_data(resp))

    async def _numbers_change(self, number: str, agent_id: str) -> dict[str, Any]:
        from unpod.management.numbers import NumberAgentResource

        return await NumberAgentResource(self._http).change(number, agent_id)

    async def _numbers_attach(self, number: str, agent_id: str) -> Any:
        from unpod.management.numbers import NumbersResource

        return await NumbersResource(self._http).attach(
            number, agent_id, number=number if number.startswith("+") else None
        )

    async def _move_number(self, number: str, agent_id: str) -> None:
        try:
            await self._numbers_change(number, agent_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 409:
                raise
            try:
                code = (exc.response.json() or {}).get("code")
            except ValueError:
                code = None
            if code != "not_attached":
                raise
            await self._numbers_attach(number, agent_id)

    async def delete(self, agent_id: str) -> None:
        """Delete the agent and every voice it speaks with."""
        await self._http.delete(f"{_BASE}/{agent_id}")


__all__ = [
    "Agent",
    "NoiseCancellation",
    "BackgroundSound",
    "ThinkingSound",
    "check_thinking_volume",
    "AgentNumbersResource",
    "AgentToolsResource",
    "AgentVoice",
    "AgentVoiceResource",
    "AgentsNamespace",
    "BackgroundSound",
    "Brain",
    "Endpoint",
    "HandoverTool",
    "Playbook",
    "Prompt",
    "Runner",
    "ToolsConfig",
    "VoicemailTool",
]
