"""AgentRunner(on_assign=...): a hook between job.ack and the bridge dial.

Order: ``job.ack`` is sent, then the hook runs with the ``JobAssign``, then
the bridge is dialed with the hook's return value as ``assign_state``. A
raising hook fails the job with ``job.completed`` and no dial is made.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from unpod._protocol import JobAssign
from unpod.connectivity import bridge_dialer
from unpod.connectivity.runner import AgentRunner


class _FakeControlWS:
    def __init__(self, inbound: list[str], events: list[str]) -> None:
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        for frame in inbound:
            self._queue.put_nowait(frame)
        self.sent: list[dict] = []
        self._events = events

    async def send(self, raw: str) -> None:
        frame = json.loads(raw)
        self.sent.append(frame)
        if frame.get("type") in ("job.ack", "job.completed"):
            self._events.append(frame["type"])

    async def recv(self) -> str:
        item = await self._queue.get()
        if item is None:
            raise ConnectionError("closed")
        return item

    def close(self) -> None:
        self._queue.put_nowait(None)


def _registered() -> str:
    return json.dumps(
        {"type": "registered", "heartbeat_interval_s": 30, "transport_ack": "dial_out"}
    )


def _assign() -> str:
    return JobAssign(
        job_id="j1",
        call_id="s1",
        agent_id="bot",
        bridge_url="ws://127.0.0.1:1/call/s1",
        call_token="tok",
        metadata={"sandbox_bundle": {"k": "v"}},
    ).model_dump_json()


async def _run_session(runner: AgentRunner, ws: _FakeControlWS) -> None:
    task = asyncio.create_task(runner._control_session(ws))
    await asyncio.sleep(0.05)
    runner._shutting_down = True
    ws.close()
    with pytest.raises(BaseException):
        await asyncio.wait_for(task, timeout=1)


def _runner(on_assign, **kw) -> AgentRunner:  # type: ignore[no-untyped-def]
    async def entrypoint(ctx):  # type: ignore[no-untyped-def]
        pass

    return AgentRunner(
        entrypoint=entrypoint,
        agent_id="bot",
        service_key="sk",
        on_assign=on_assign,
        **kw,
    )


@pytest.mark.anyio
async def test_ack_then_hook_then_dial_with_assign_state(monkeypatch) -> None:
    events: list[str] = []
    dial_kwargs: dict = {}

    async def on_assign(assign: JobAssign) -> dict:
        events.append("hook")
        assert assign.metadata["sandbox_bundle"] == {"k": "v"}
        return {"tool_log": [1]}

    async def fake_dial(url, **kw) -> None:  # type: ignore[no-untyped-def]
        events.append("dial")
        dial_kwargs.update(kw)

    monkeypatch.setattr(bridge_dialer, "dial_bridge", fake_dial)
    runner = _runner(on_assign, hello_capabilities=["take_back"])
    ws = _FakeControlWS([_registered(), _assign()], events)
    await _run_session(runner, ws)

    assert events == ["job.ack", "hook", "dial"]
    assert dial_kwargs["assign_state"] == {"tool_log": [1]}
    assert dial_kwargs["capabilities"] == ["take_back"]


@pytest.mark.anyio
async def test_hook_error_fails_the_job_and_never_dials(monkeypatch) -> None:
    events: list[str] = []

    async def on_assign(_assign: JobAssign) -> None:
        events.append("hook")
        raise RuntimeError("bundle unreadable")

    async def fake_dial(url, **kw) -> None:  # type: ignore[no-untyped-def]
        events.append("dial")

    monkeypatch.setattr(bridge_dialer, "dial_bridge", fake_dial)
    runner = _runner(on_assign)
    ws = _FakeControlWS([_registered(), _assign()], events)
    await _run_session(runner, ws)

    assert events == ["job.ack", "hook", "job.completed"]
    done = [f for f in ws.sent if f.get("type") == "job.completed"]
    assert done[0]["job_id"] == "j1"
    assert done[0]["final_state"] == "failed"
    assert "j1" not in runner._jobs


@pytest.mark.anyio
async def test_no_hook_dials_with_no_assign_state(monkeypatch) -> None:
    dial_kwargs: dict = {}

    async def fake_dial(url, **kw) -> None:  # type: ignore[no-untyped-def]
        dial_kwargs.update(kw)

    monkeypatch.setattr(bridge_dialer, "dial_bridge", fake_dial)
    runner = _runner(None)
    ws = _FakeControlWS([_registered(), _assign()], [])
    await _run_session(runner, ws)

    assert dial_kwargs["assign_state"] is None
    assert dial_kwargs["capabilities"] == []


@pytest.mark.anyio
async def test_job_cancel_cancels_a_running_hook() -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def on_assign(_assign: JobAssign) -> None:
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    runner = _runner(on_assign)
    ws = _FakeControlWS([_registered(), _assign()], [])
    task = asyncio.create_task(runner._control_session(ws))
    await asyncio.wait_for(started.wait(), timeout=1)
    ws._queue.put_nowait(json.dumps({"type": "job.cancel", "job_id": "j1"}))
    await asyncio.wait_for(cancelled.wait(), timeout=1)
    runner._shutting_down = True
    ws.close()
    with pytest.raises(BaseException):
        await asyncio.wait_for(task, timeout=1)
    assert not [f for f in ws.sent if f.get("type") == "job.completed"]


async def _dialed_capabilities(monkeypatch, state, **kw) -> list[str]:  # type: ignore[no-untyped-def]
    dial_kwargs: dict = {}

    async def on_assign(_assign: JobAssign):  # type: ignore[no-untyped-def]
        return state

    async def fake_dial(url, **dkw) -> None:  # type: ignore[no-untyped-def]
        dial_kwargs.update(dkw)

    monkeypatch.setattr(bridge_dialer, "dial_bridge", fake_dial)
    runner = _runner(on_assign, **kw)
    ws = _FakeControlWS([_registered(), _assign()], [])
    await _run_session(runner, ws)
    assert dial_kwargs["assign_state"] is state
    return dial_kwargs["capabilities"]


@pytest.mark.anyio
async def test_dict_capabilities_override_the_runner_list(monkeypatch) -> None:
    caps = await _dialed_capabilities(
        monkeypatch,
        {"capabilities": ["take_back"], "bundle": {}},
        hello_capabilities=["guard_recovery"],
    )
    assert caps == ["take_back"]


@pytest.mark.anyio
async def test_attribute_capabilities_override_the_runner_list(monkeypatch) -> None:
    class _State:
        capabilities = ["guard_recovery", "take_back"]

    caps = await _dialed_capabilities(
        monkeypatch, _State(), hello_capabilities=["other"]
    )
    assert caps == ["guard_recovery", "take_back"]


@pytest.mark.anyio
async def test_empty_job_capabilities_announce_none(monkeypatch) -> None:
    caps = await _dialed_capabilities(
        monkeypatch, {"capabilities": []}, hello_capabilities=["take_back"]
    )
    assert caps == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    "state",
    [None, {"bundle": {}}, {"capabilities": "take_back"}, {"capabilities": [1]}],
)
async def test_no_valid_job_capabilities_fall_back(monkeypatch, state) -> None:  # type: ignore[no-untyped-def]
    caps = await _dialed_capabilities(
        monkeypatch, state, hello_capabilities=["guard_recovery"]
    )
    assert caps == ["guard_recovery"]
