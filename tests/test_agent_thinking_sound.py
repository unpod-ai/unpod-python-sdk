"""Thinking sound: a short clip the caller hears while the agent works out its reply.

Off by default (no key sent, no sound played). Independent of the ambience:
picking one never sends, implies or changes the other. Every create surface is
covered because each builds its own request body: ``client.agents.voice``
(``/v1/agents``), ``client.agent.voice`` (``/v1/agent/voice``) and the
deprecated ``client.pipes``.
"""

import warnings
from unittest.mock import AsyncMock

import pytest

from unpod import AsyncClient, Prompt, ThinkingSound
from unpod.agents import check_thinking_volume

_VOICE = {
    "agent_id": "support",
    "voice_profile_id": "vp_1",
    "name": "support",
    "brain": {"type": "prompt", "ref": "You are helpful."},
    "thinking_sound": "keyboard_typing",
    "thinking_sound_volume": 0.5,
}

_PIPE = {
    "pipe_id": "PIPE_1",
    "project_id": "proj_1",
    "name": "support",
    "voice_profile_id": "vp_1",
    "agent_id": "support-abc",
    "recording": False,
    "max_call_duration_s": 3600,
    "thinking_sound": "busy_call_center",
}


def _client() -> AsyncClient:
    return AsyncClient(api_key="test", base_url="https://example.test")


def test_the_enum_offers_the_three_presets_and_off() -> None:
    assert {s.value for s in ThinkingSound} == {
        "keyboard_typing",
        "realistic_office",
        "busy_call_center",
        "none",
    }


@pytest.mark.parametrize("bad", [-0.1, 1.01, 40])
def test_a_level_outside_the_range_is_refused(bad) -> None:
    with pytest.raises(ValueError, match="thinking_sound_volume"):
        check_thinking_volume(bad)


def test_none_level_passes_through() -> None:
    assert check_thinking_volume(None) is None


# ── client.agents.voice.create — /v1/agents ────────────────────────────────


@pytest.mark.anyio
async def test_create_sends_the_preset_and_its_level() -> None:
    client = _client()
    client.agents.voice._http.post = AsyncMock(return_value=_VOICE)

    voice = await client.agents.voice.create(
        "support",
        brain=Prompt("You are helpful."),
        thinking_sound=ThinkingSound.keyboard_typing,
        thinking_sound_volume=0.5,
    )

    body = client.agents.voice._http.post.await_args.kwargs["json"]
    assert body["thinking_sound"] == "keyboard_typing"
    assert body["thinking_sound_volume"] == 0.5
    assert voice.thinking_sound == "keyboard_typing"
    assert voice.thinking_sound_volume == 0.5


@pytest.mark.anyio
async def test_a_plain_string_works_too() -> None:
    client = _client()
    client.agents.voice._http.post = AsyncMock(return_value=_VOICE)

    await client.agents.voice.create(
        "support", brain=Prompt("x"), thinking_sound="realistic_office"
    )

    body = client.agents.voice._http.post.await_args.kwargs["json"]
    assert body["thinking_sound"] == "realistic_office"
    assert "thinking_sound_volume" not in body


@pytest.mark.anyio
async def test_no_arguments_send_no_thinking_keys() -> None:
    """Off by default: nothing is sent, so the platform plays nothing."""
    client = _client()
    client.agents.voice._http.post = AsyncMock(return_value=_VOICE)

    await client.agents.voice.create("support", brain=Prompt("x"))

    body = client.agents.voice._http.post.await_args.kwargs["json"]
    assert "thinking_sound" not in body
    assert "thinking_sound_volume" not in body


@pytest.mark.anyio
async def test_a_bad_level_fails_before_the_request() -> None:
    client = _client()
    client.agents.voice._http.post = AsyncMock(return_value=_VOICE)

    with pytest.raises(ValueError):
        await client.agents.voice.create(
            "support",
            brain=Prompt("x"),
            thinking_sound="keyboard_typing",
            thinking_sound_volume=60,
        )
    client.agents.voice._http.post.assert_not_awaited()


@pytest.mark.anyio
async def test_the_thinking_sound_does_not_touch_the_ambience() -> None:
    client = _client()
    client.agents.voice._http.post = AsyncMock(return_value=_VOICE)

    await client.agents.voice.create(
        "support", brain=Prompt("x"), thinking_sound="keyboard_typing"
    )

    body = client.agents.voice._http.post.await_args.kwargs["json"]
    assert not any(key.startswith("background_sound") for key in body)


# ── client.agents.update ────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_update_can_switch_it_off() -> None:
    client = _client()
    client.agents._http.put = AsyncMock(
        return_value={"agent_id": "support", "voices": []}
    )

    await client.agents.update("support", thinking_sound=ThinkingSound.none)

    body = client.agents._http.put.await_args.kwargs["json"]
    assert body == {"thinking_sound": "none"}


@pytest.mark.anyio
async def test_update_can_change_the_level_alone() -> None:
    client = _client()
    client.agents._http.put = AsyncMock(
        return_value={
            "agent_id": "support",
            "voices": [],
            "thinking_sound": "keyboard_typing",
            "thinking_sound_volume": 0.8,
        }
    )

    agent = await client.agents.update("support", thinking_sound_volume=0.8)

    body = client.agents._http.put.await_args.kwargs["json"]
    assert body == {"thinking_sound_volume": 0.8}
    assert agent.thinking_sound == "keyboard_typing"


@pytest.mark.anyio
async def test_an_unrelated_update_sends_no_thinking_key() -> None:
    client = _client()
    client.agents._http.put = AsyncMock(
        return_value={"agent_id": "support", "voices": []}
    )

    await client.agents.update("support", name="Renamed")

    body = client.agents._http.put.await_args.kwargs["json"]
    assert "thinking_sound" not in body
    assert "thinking_sound_volume" not in body


# ── client.agent.voice.create — /v1/agent/voice ────────────────────────────


@pytest.mark.anyio
async def test_the_unified_create_route_carries_it() -> None:
    client = _client()
    client.agent.voice._http.post = AsyncMock(return_value=_PIPE)

    pipe = await client.agent.voice.create(
        "support",
        agent_id="support-abc",
        thinking_sound=ThinkingSound.busy_call_center,
        thinking_sound_volume=0.7,
    )

    body = client.agent.voice._http.post.await_args.kwargs["json"]
    assert body["thinking_sound"] == "busy_call_center"
    assert body["thinking_sound_volume"] == 0.7
    assert pipe.thinking_sound == "busy_call_center"


@pytest.mark.anyio
async def test_the_unified_route_checks_the_level() -> None:
    client = _client()
    client.agent.voice._http.post = AsyncMock(return_value=_PIPE)

    with pytest.raises(ValueError):
        await client.agent.voice.create(
            "support", agent_id="a", thinking_sound_volume=1.5
        )
    client.agent.voice._http.post.assert_not_awaited()


# ── client.pipes (deprecated) ───────────────────────────────────────────────


@pytest.mark.anyio
async def test_the_deprecated_pipe_create_carries_it() -> None:
    client = _client()
    client.pipes._http.post = AsyncMock(return_value=_PIPE)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        pipe = await client.pipes.create(
            "support", agent_id="support-abc", thinking_sound="busy_call_center"
        )

    body = client.pipes._http.post.await_args.kwargs["json"]
    assert body["thinking_sound"] == "busy_call_center"
    assert "thinking_sound_volume" not in body
    assert pipe.thinking_sound == "busy_call_center"
