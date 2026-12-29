"""0.8.0 bridge protocol: hello capabilities, take_back, tool_log, job.result,
and CallContext.assign_state."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from unpod._protocol import (
    HelloEvent,
    JobResultVerb,
    TakeBackEvent,
    ToolLogVerb,
    parse_bridge_event,
)
from unpod.connectivity.bridge_server import handle_bridge_connection
from unpod.connectivity.session import Session

# -- HelloEvent.capabilities --------------------------------------------------


def test_hello_capabilities_round_trip() -> None:
    hello = HelloEvent(protocol_version=2, capabilities=["guard_recovery", "take_back"])

    parsed = parse_bridge_event(hello.model_dump_json())

    assert isinstance(parsed, HelloEvent)
    assert parsed.capabilities == ["guard_recovery", "take_back"]


def test_hello_from_an_old_peer_parses_with_no_capabilities() -> None:
    raw = json.dumps(
        {
            "event": "hello",
            "protocol_version": 2,
            "supported_events": [],
            "supported_verbs": [],
        }
    )

    parsed = parse_bridge_event(raw)

    assert isinstance(parsed, HelloEvent)
    assert parsed.capabilities == []


# -- new verbs: wire shape ----------------------------------------------------


def test_take_back_parses() -> None:
    raw = json.dumps(
        {"event": "take_back", "spoken": "Your slot is", "note": "n", "turn_id": 3}
    )

    parsed = parse_bridge_event(raw)

    assert isinstance(parsed, TakeBackEvent)
    assert (parsed.spoken, parsed.note, parsed.turn_id) == ("Your slot is", "n", 3)


def test_take_back_keeps_unknown_fields() -> None:
    parsed = parse_bridge_event('{"event":"take_back","spoken":"x","claims":["a"]}')

    assert parsed.model_dump()["claims"] == ["a"]


def test_tool_log_round_trip() -> None:
    entries = [{"tool": "crm_lookup", "status": "ok", "ms": 120}]

    parsed = parse_bridge_event(ToolLogVerb(entries=entries).model_dump_json())

    assert isinstance(parsed, ToolLogVerb)
    assert parsed.event == "tool_log"
    assert parsed.entries == entries


def test_job_result_round_trip() -> None:
    payload = {"metrics": {"pass": 4}, "steps": [{"node": "a"}]}

    parsed = parse_bridge_event(JobResultVerb(payload=payload).model_dump_json())

    assert isinstance(parsed, JobResultVerb)
    assert parsed.event == "job.result"
    assert parsed.payload == payload


# -- Session API --------------------------------------------------------------


@pytest.mark.anyio
async def test_send_tool_log_sends_the_verb() -> None:
    bridge = MagicMock()
    bridge.send_verb = AsyncMock()
    session = Session(bridge=bridge)

    await session.send_tool_log([{"tool": "t", "status": "ok"}])

    verb = bridge.send_verb.await_args.args[0]
    assert isinstance(verb, ToolLogVerb)
    assert verb.entries == [{"tool": "t", "status": "ok"}]


@pytest.mark.anyio
async def test_send_job_result_sends_the_verb() -> None:
    bridge = MagicMock()
    bridge.send_verb = AsyncMock()
    session = Session(bridge=bridge)

    await session.send_job_result({"ok": True})

    verb = bridge.send_verb.await_args.args[0]
    assert isinstance(verb, JobResultVerb)
    assert verb.payload == {"ok": True}


@pytest.mark.anyio
async def test_take_back_fires_the_hook_and_does_not_end_the_session() -> None:
    bridge = MagicMock()
    bridge.send_verb = AsyncMock()
    bridge.recv_event = AsyncMock(
        side_effect=[
            TakeBackEvent(spoken="heard", note="why"),
            ConnectionError("closed"),
        ]
    )
    session = Session(bridge=bridge)
    got: list[TakeBackEvent] = []

    @session.on("take_back")
    async def _on_take_back(event: TakeBackEvent) -> None:
        got.append(event)

    await session.run()

    assert [(e.spoken, e.note) for e in got] == [("heard", "why")]
    # Both events were read: take_back did not end the loop.
    assert bridge.recv_event.await_count == 2


# -- bridge server: hello + assign_state --------------------------------------


class _FakeWS:
    def __init__(self, inbound: list[str]) -> None:
        self._inbound = inbound
        self.sent: list[str] = []

    async def send(self, raw: str) -> None:
        self.sent.append(raw)

    async def recv(self) -> str:
        if not self._inbound:
            raise StopAsyncIteration
        return self._inbound.pop(0)

    async def close(self) -> None:
        pass


def _handshake(metadata: dict) -> list[str]:
    return [
        '{"event":"hello.ack","protocol_version":2,'
        '"negotiated_events":[],"negotiated_verbs":[],'
        '"call_id":"s1","session_id":"s1","job_id":"j1","room_id":"s1"}',
        json.dumps(
            {
                "event": "call.started",
                "session_id": "s1",
                "job_id": "j1",
                "room_id": "s1",
                "metadata": metadata,
            }
        ),
    ]


@pytest.mark.anyio
async def test_hello_announces_capabilities_and_new_verbs() -> None:
    async def entrypoint(_ctx) -> None:
        pass

    ws = _FakeWS(_handshake({}))
    await handle_bridge_connection(
        ws, entrypoint=entrypoint, agent_id="a", capabilities=["take_back"]
    )

    hello = json.loads(ws.sent[0])
    assert hello["event"] == "hello"
    assert hello["capabilities"] == ["take_back"]
    assert "take_back" in hello["supported_events"]
    assert {"tool_log", "job.result"} <= set(hello["supported_verbs"])


@pytest.mark.anyio
async def test_hello_without_capabilities_sends_an_empty_list() -> None:
    async def entrypoint(_ctx) -> None:
        pass

    ws = _FakeWS(_handshake({}))
    await handle_bridge_connection(ws, entrypoint=entrypoint, agent_id="a")

    assert json.loads(ws.sent[0])["capabilities"] == []


@pytest.mark.anyio
async def test_assign_state_reaches_the_context_and_not_data() -> None:
    seen: dict = {}
    state = {"bundle": {"prompt": "p"}, "tool_vars": {"name": "Asha"}}

    async def entrypoint(ctx) -> None:  # type: ignore[no-untyped-def]
        seen["assign_state"] = ctx.assign_state
        seen["data"] = dict(ctx.data)

    # The caller's data tries to smuggle its own assign_state / bundle.
    ws = _FakeWS(
        _handshake({"data": {"assign_state": "fake", "x": 1}, "agent_id": "ag"})
    )
    await handle_bridge_connection(
        ws, entrypoint=entrypoint, agent_id="a", assign_state=state
    )

    assert seen["assign_state"] is state
    assert seen["data"] == {"assign_state": "fake", "x": 1, "agent_id": "ag"}
    assert "bundle" not in seen["data"] and "tool_vars" not in seen["data"]


@pytest.mark.anyio
async def test_assign_state_defaults_to_none() -> None:
    seen: dict = {}

    async def entrypoint(ctx) -> None:  # type: ignore[no-untyped-def]
        seen["assign_state"] = ctx.assign_state

    ws = _FakeWS(_handshake({}))
    await handle_bridge_connection(ws, entrypoint=entrypoint, agent_id="a")

    assert seen["assign_state"] is None


@pytest.mark.anyio
async def test_dial_bridge_passes_assign_state_and_capabilities() -> None:
    import websockets

    from unpod.connectivity.bridge_dialer import dial_bridge

    seen: dict = {}

    async def fake_worker(ws) -> None:  # type: ignore[no-untyped-def]
        seen["hello"] = json.loads(await ws.recv())
        for frame in _handshake({}):
            await ws.send(frame)
        try:
            await ws.recv()
        except websockets.ConnectionClosed:
            pass

    async def entrypoint(ctx) -> None:  # type: ignore[no-untyped-def]
        seen["assign_state"] = ctx.assign_state

    async with websockets.serve(fake_worker, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        await dial_bridge(
            f"ws://127.0.0.1:{port}/call/s1",
            call_token="t",
            entrypoint=entrypoint,
            agent_id="a",
            assign_state={"k": 1},
            capabilities=["guard_recovery"],
        )

    assert seen["assign_state"] == {"k": 1}
    assert seen["hello"]["capabilities"] == ["guard_recovery"]


# -- guard.blocked ------------------------------------------------------------


def test_guard_blocked_parses_with_defaults_and_extra() -> None:
    from unpod._protocol import GuardBlockedEvent

    parsed = parse_bridge_event('{"event":"guard.blocked","turn_id":4,"x":1}')

    assert isinstance(parsed, GuardBlockedEvent)
    assert parsed.turn_id == 4
    assert (parsed.spoken, parsed.claims) == ("", [])
    assert (parsed.mismatch, parsed.answered, parsed.recover) == (False,) * 3
    assert parsed.model_dump()["x"] == 1


def test_guard_blocked_round_trip() -> None:
    from unpod._protocol import GuardBlockedEvent

    ev = GuardBlockedEvent(
        turn_id=7, spoken="It costs", claims=["total"], mismatch=True, recover=True
    )

    assert parse_bridge_event(ev.model_dump_json()) == ev


def test_text_verbs_default_to_turn_zero() -> None:
    from unpod._protocol import AgentTextDeltaEvent, AgentTextEndEvent

    assert json.loads(AgentTextDeltaEvent(text="hi").model_dump_json())["turn_id"] == 0
    assert json.loads(AgentTextEndEvent().model_dump_json())["turn_id"] == 0


@pytest.mark.anyio
async def test_hello_advertises_guard_blocked() -> None:
    async def entrypoint(_ctx) -> None:
        pass

    ws = _FakeWS(_handshake({}))
    await handle_bridge_connection(ws, entrypoint=entrypoint, agent_id="a")

    assert "guard.blocked" in json.loads(ws.sent[0])["supported_events"]


class _RecoveringAdapter:
    def __init__(self, *, with_recover: bool = True) -> None:
        self.calls: list[str] = []
        self.skipped = 0
        if not with_recover:
            self.recover = None  # type: ignore[assignment]

    async def turn(self, text, context=None):  # type: ignore[no-untyped-def]
        return ""

    async def stream(self, text, context=None, **_kw):  # type: ignore[no-untyped-def]
        self.calls.append(f"stream:{text}")
        yield "ok"

    async def recover(self):  # type: ignore[no-untyped-def]
        self.calls.append("recover")
        yield "Let me "
        yield "check."

    def skip_recovery(self) -> None:
        self.skipped += 1

    def assist(self, text: str) -> None:
        pass


def _session_with(events: list, adapter) -> tuple[Session, MagicMock]:  # type: ignore[no-untyped-def]
    bridge = MagicMock()
    bridge.send_verb = AsyncMock()
    bridge.recv_event = AsyncMock(side_effect=[*events, ConnectionError("closed")])
    session = Session(bridge=bridge)
    session.dialog_machine = adapter
    return session, bridge


def _sent(bridge: MagicMock) -> list:
    return [c.args[0] for c in bridge.send_verb.await_args_list]


@pytest.mark.anyio
async def test_guard_blocked_fires_hook_without_a_round() -> None:
    from unpod._protocol import GuardBlockedEvent

    adapter = _RecoveringAdapter()
    ev = GuardBlockedEvent(turn_id=3, spoken="It is", claims=["total"])
    session, bridge = _session_with([ev], adapter)
    got: list = []

    @session.on("guard_blocked")
    async def _h(event) -> None:  # type: ignore[no-untyped-def]
        got.append(event)

    await session.run()

    assert got == [ev]
    assert adapter.calls == []
    assert _sent(bridge) == []


@pytest.mark.anyio
async def test_guard_blocked_recover_runs_one_round_with_the_turn_id() -> None:
    from unpod._protocol import (
        AgentTextDeltaEvent,
        AgentTextEndEvent,
        GuardBlockedEvent,
        UserTextEvent,
    )

    adapter = _RecoveringAdapter()
    order: list[str] = []
    ev = GuardBlockedEvent(turn_id=5, spoken="It is", recover=True)
    session, bridge = _session_with([ev, UserTextEvent(text="ok then")], adapter)

    @session.on("guard_blocked")
    async def _h(event) -> None:  # type: ignore[no-untyped-def]
        order.append("hook")

    @session.on("agent_turn")
    async def _a(text) -> None:  # type: ignore[no-untyped-def]
        order.append(f"agent:{text}")

    await session.run()

    # The hook (history repair) runs before the round; then a normal turn.
    assert order == ["hook", "agent:Let me check.", "agent:ok"]
    assert adapter.calls == ["recover", "stream:ok then"]
    sent = _sent(bridge)
    assert sent[:3] == [
        AgentTextDeltaEvent(text="Let me ", turn_id=5),
        AgentTextDeltaEvent(text="check.", turn_id=5),
        AgentTextEndEvent(turn_id=5),
    ]
    # The user turn after it keeps the default "current turn" id.
    assert sent[3:] == [AgentTextDeltaEvent(text="ok"), AgentTextEndEvent()]


@pytest.mark.anyio
async def test_guard_blocked_recover_without_recover_ends_the_round() -> None:
    from unpod._protocol import AgentTextEndEvent, GuardBlockedEvent

    adapter = _RecoveringAdapter(with_recover=False)
    ev = GuardBlockedEvent(turn_id=9, recover=True)
    session, bridge = _session_with([ev], adapter)

    await session.run()

    assert adapter.calls == []
    assert adapter.skipped == 1
    assert _sent(bridge) == [AgentTextEndEvent(turn_id=9)]
