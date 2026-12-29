"""SuperDialogAdapter with superdialog's PromptAgent (superdialog >= 0.4).

A Runner that assigns a PromptAgent must get the same three things a
DialogMachine gets: auto-wrapping, its LLM calls on the usage ledger, and its
history corrected to what the caller heard after a barge-in.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from unpod.adapters.superdialog import SuperDialogAdapter
from unpod.connectivity.session import Session


class _PromptAgentLike:
    """The parts of PromptAgent the adapter reads."""

    def __init__(self) -> None:
        self.hooks = SimpleNamespace(on_round_end=None)
        self.corrected: list[str] = []

    def correct_last_reply(self, spoken: str, note: str = "") -> None:
        self.corrected.append(spoken)


def _round(usage: dict | None, tool_calls: list | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        model="openai/gpt-4.1-mini",
        started=10.0,
        ended=10.25,
        messages=[{"role": "user", "content": "hi"}],
        usage=usage,
        tool_calls=tool_calls or [],
    )


@pytest.mark.anyio
async def test_prompt_agent_rounds_reach_the_llm_callback() -> None:
    dm = _PromptAgentLike()
    adapter = SuperDialogAdapter(dm)
    events: list = []

    async def _cb(event) -> None:  # noqa: ANN001
        events.append(event)

    adapter.register_llm_callback(_cb)
    dm.hooks.on_round_end(
        _round(
            {
                "prompt_tokens": 120,
                "completion_tokens": 30,
                "cache_read_tokens": 100,
                "cache_write_tokens": 5,
            }
        )
    )
    await asyncio.sleep(0)

    [event] = events
    assert (event.tokens_in, event.tokens_out) == (120, 30)
    assert (event.cached, event.cache_write) == (100, 5)
    assert event.model == "openai/gpt-4.1-mini"
    assert event.latency_ms == pytest.approx(250.0)
    assert (event.call_type, event.node_id) == ("generate_reply", "prompt")
    assert event.prompt_messages == [{"role": "user", "content": "hi"}]


@pytest.mark.anyio
async def test_a_round_without_usage_reports_zero_tokens() -> None:
    dm = _PromptAgentLike()
    adapter = SuperDialogAdapter(dm)
    events: list = []

    async def _cb(event) -> None:  # noqa: ANN001
        events.append(event)

    adapter.register_llm_callback(_cb)
    dm.hooks.on_round_end(_round(None, tool_calls=[{"name": "end_call"}]))
    await asyncio.sleep(0)

    assert (events[0].tokens_in, events[0].tokens_out) == (0, 0)
    assert events[0].response_json == [{"name": "end_call"}]


@pytest.mark.anyio
async def test_a_failing_callback_does_not_reach_the_turn() -> None:
    dm = _PromptAgentLike()
    adapter = SuperDialogAdapter(dm)

    async def _cb(_event) -> None:  # noqa: ANN001
        raise RuntimeError("ledger down")

    adapter.register_llm_callback(_cb)
    dm.hooks.on_round_end(_round({"prompt_tokens": 1}))

    for task in list(adapter._round_tasks):
        await task  # contained: awaiting it does not raise


def test_mark_interrupted_corrects_a_prompt_agents_last_reply() -> None:
    dm = _PromptAgentLike()
    adapter = SuperDialogAdapter(dm)

    adapter.mark_interrupted("Your total is")
    adapter.mark_interrupted(None)

    assert dm.corrected == ["Your total is"]


def test_a_session_auto_wraps_a_prompt_agent() -> None:
    cls = type("PromptAgent", (_PromptAgentLike,), {})
    cls.__module__ = "superdialog.agents.prompt_agent"
    session = Session(bridge=MagicMock())

    session.dialog_machine = cls()

    assert isinstance(session.dialog_machine, SuperDialogAdapter)


@pytest.mark.anyio
async def test_a_real_prompt_agent_streams_and_meters() -> None:
    superdialog = pytest.importorskip("superdialog")
    if not hasattr(superdialog, "PromptAgent"):
        pytest.skip("needs superdialog >= 0.4 (PromptAgent)")
    from superdialog.llm.provider import StreamChunk

    class _Provider:
        model = "fake/model"

        async def stream(self, messages, **_kw):  # noqa: ANN001, ANN201
            yield StreamChunk(text="Hello there", tool_call_delta=None, done=False)
            yield StreamChunk(
                text=None,
                tool_call_delta=None,
                done=True,
                usage={"prompt_tokens": 12, "completion_tokens": 3},
            )

    adapter = SuperDialogAdapter(superdialog.PromptAgent("Be brief.", _Provider()))
    events: list = []

    async def _cb(event) -> None:  # noqa: ANN001
        events.append(event)

    adapter.register_llm_callback(_cb)
    chunks = [c async for c in adapter.stream("hi")]
    await asyncio.sleep(0)

    assert "".join(chunks) == "Hello there"
    assert [(e.model, e.tokens_in, e.tokens_out) for e in events] == [
        ("fake/model", 12, 3)
    ]
