"""Tests for ``client.telephony.rooms`` and the ``multi_party_call`` answer verb.

Routes come from ``CALL_API_PATHS`` (unpod's SBC proxy, ``platform/sbc/v1/rooms``);
bodies follow SuperSBC's rooms API. The answer verb was checked against
SuperSBC's ``MultiPartyCallAction`` (``type: multi_party_call``, ``name``, ``role``).
"""

from __future__ import annotations

import httpx
import pytest

from unpod.telephony import (
    CALL_API_PATHS,
    AnswerResponse,
    Room,
    RoomMemberAdded,
    RoomToken,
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
        self.calls.append(("GET", path, params, None))
        return self._reply("GET", path)

    async def post(self, path, json=None, headers=None, timeout=None):
        self.calls.append(("POST", path, json, headers))
        return self._reply("POST", path)

    async def delete(self, path):
        self.calls.append(("DELETE", path, None, None))
        if self.error:
            raise self.error


ROOM = {
    "room_id": "r1",
    "org_id": "prod_7",
    "name": "standup",
    "mode": "conference",
    "members": [
        {"id": "alice", "kind": "sip", "role": "speaker", "muted": False, "held": False}
    ],
    "stats": {"ticks": 3},
}


def test_room_routes_are_on_the_sbc_proxy():
    assert _p("create_room") == "/sbc/v1/rooms"
    assert _p("add_member", room_id="r1") == "/sbc/v1/rooms/r1/members"
    assert (
        _p("mute_member", room_id="r1", member_id="m")
        == "/sbc/v1/rooms/r1/members/m/mute"
    )
    assert _p("create_room_token", room_id="r1") == "/sbc/v1/rooms/r1/tokens"


@pytest.mark.anyio
async def test_create_list_get_end():
    http = _FakeHTTP(
        {
            ("POST", _p("create_room")): _env(ROOM),
            ("GET", _p("list_rooms")): _env({"rooms": [ROOM]}),
            ("GET", _p("get_room", room_id="r1")): ROOM,
        }
    )
    rooms = TelephonyNamespace(http).rooms
    room = await rooms.create(name="standup", max_members=5, empty_timeout_secs=30)
    assert isinstance(room, Room) and room.members[0].id == "alice"
    assert http.calls[0][2] == {
        "name": "standup",
        "max_members": 5,
        "empty_timeout_secs": 30,
    }
    listed = await rooms.list(name="standup")
    assert [r.room_id for r in listed] == ["r1"]
    assert http.calls[1][2] == {"name": "standup"}
    assert (await rooms.get("r1")).mode == "conference"
    await rooms.end("r1")
    assert http.calls[-1][:2] == ("DELETE", "/sbc/v1/rooms/r1")


@pytest.mark.anyio
async def test_add_phone_and_bot_members():
    http = _FakeHTTP(
        {
            ("POST", _p("add_member", room_id="r1")): {
                "room_id": "r1",
                "member_id": "alice",
                "kind": "sip",
                "call_id": "c9",
                "status": "dialing",
            }
        }
    )
    rooms = TelephonyNamespace(http).rooms
    added = await rooms.add_phone(
        "r1", "+911", "+912", member_id="alice", ring_timeout=20, idempotency_key="k1"
    )
    assert isinstance(added, RoomMemberAdded) and added.call_id == "c9"
    _, path, body, headers = http.calls[0]
    assert path == "/sbc/v1/rooms/r1/members"
    assert body == {
        "kind": "sip",
        "from": "+911",
        "to": "+912",
        "member_id": "alice",
        "ring_timeout": 20,
    }
    assert headers == {"Idempotency-Key": "k1"}
    await rooms.add_bot(
        "r1", "wss://bot.example/ws", member_id="notes", role="listener"
    )
    assert http.calls[1][2] == {
        "kind": "stream",
        "url": "wss://bot.example/ws",
        "member_id": "notes",
        "role": "listener",
    }


@pytest.mark.anyio
async def test_member_controls():
    http = _FakeHTTP()
    rooms = TelephonyNamespace(http).rooms
    await rooms.mute("r1", "alice")
    await rooms.unmute("r1", "alice")
    await rooms.hold("r1", "alice")
    await rooms.unhold("r1", "alice")
    await rooms.set_role("r1", "alice", "listener")
    await rooms.remove_member("r1", "alice")
    assert [(c[0], c[1], c[2]) for c in http.calls] == [
        ("POST", "/sbc/v1/rooms/r1/members/alice/mute", {"muted": True}),
        ("POST", "/sbc/v1/rooms/r1/members/alice/mute", {"muted": False}),
        ("POST", "/sbc/v1/rooms/r1/members/alice/hold", {"held": True}),
        ("POST", "/sbc/v1/rooms/r1/members/alice/hold", {"held": False}),
        ("POST", "/sbc/v1/rooms/r1/members/alice/role", {"role": "listener"}),
        ("DELETE", "/sbc/v1/rooms/r1/members/alice", None),
    ]


@pytest.mark.anyio
async def test_member_id_is_quoted():
    http = _FakeHTTP()
    await TelephonyNamespace(http).rooms.mute("r1", "a/b")
    assert http.calls[0][1] == "/sbc/v1/rooms/r1/members/a%2Fb/mute"


@pytest.mark.anyio
async def test_token_and_recording():
    tok = {
        "token": "t.s",
        "room_id": "r1",
        "member_id": "b1",
        "role": "speaker",
        "expires_at": 9,
        "ice_servers": [{"urls": ["turn:x"]}],
        "join_url": "https://api.example/sbc/v1/rooms/join?target=prod",
    }
    http = _FakeHTTP(
        {
            ("POST", _p("create_room_token", room_id="r1")): tok,
            ("POST", _p("start_room_recording", room_id="r1")): {
                "room_id": "r1",
                "recording_id": "x",
                "per_participant": True,
            },
        }
    )
    rooms = TelephonyNamespace(http).rooms
    t = await rooms.create_token("r1", "b1", ttl_secs=60)
    assert (
        isinstance(t, RoomToken)
        and t.join_url.endswith("target=prod")
        and t.ice_servers
    )
    assert http.calls[0][2] == {"member_id": "b1", "ttl_secs": 60}
    rec = await rooms.start_recording("r1", per_participant=True)
    assert rec.recording_id == "x" and http.calls[1][2] == {"per_participant": True}
    await rooms.stop_recording("r1")
    assert http.calls[2][:2] == ("DELETE", "/sbc/v1/rooms/r1/recording")


@pytest.mark.anyio
async def test_rooms_disabled_maps_to_api_error():
    req = httpx.Request("POST", "https://x/sbc/v1/rooms")
    resp = httpx.Response(403, json={"detail": "rooms_disabled"}, request=req)
    http = _FakeHTTP(error=httpx.HTTPStatusError("403", request=req, response=resp))
    with pytest.raises(TelephonyAPIError) as e:
        await TelephonyNamespace(http).rooms.create()
    assert e.value.status_code == 403 and e.value.code == "rooms_disabled"


def test_multi_party_call_answer_verb():
    r = AnswerResponse().speak("Joining").multi_party_call("standup", role="Listener")
    assert r.actions[1] == {
        "type": "multi_party_call",
        "name": "standup",
        "role": "Listener",
    }
    assert '<MultiPartyCall role="Listener">standup</MultiPartyCall>' in r.to_xml()
    assert AnswerResponse().multi_party_call("a&b").actions == [
        {"type": "multi_party_call", "name": "a&b"}
    ]
    assert (
        "<MultiPartyCall>a&amp;b</MultiPartyCall>"
        in AnswerResponse().multi_party_call("a&b").to_xml()
    )
    with pytest.raises(ValueError):
        AnswerResponse().multi_party_call("")
