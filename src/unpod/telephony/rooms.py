"""Multi-party rooms (preview): ``client.telephony.rooms``.

A room is a conference where phones, browsers and AI bots meet. The server
mixes the audio: everyone hears everyone but themselves. Two kinds, set per
org by Unpod: ``conference`` (everyone talks, up to 50) and ``webinar`` (1-2
speakers, a listen-only audience).

Words used here:

- room: one conference (``room_id``); optional ``name``, unique per org while it lives
- member: one participant (``member_id``): a phone call (``kind="sip"``), a bot
  over WebSocket (``kind="stream"``) or a browser (``kind="webrtc"``)
- role: ``speaker`` (heard) or ``listener`` (hears the room, never heard)

Example::

    room = await client.telephony.rooms.create(name="standup")
    await client.telephony.rooms.add_phone(room.room_id, "+919000000001",
                                           "+919811111111", member_id="alice")
    await client.telephony.rooms.add_bot(room.room_id, "wss://bot.example.com/ws",
                                         member_id="notes", role="listener")
    tok = await client.telephony.rooms.create_token(room.room_id, "browser-1")
    # hand tok.token, tok.ice_servers and tok.join_url to the browser page:
    #   joinRoom({ joinUrl, token, iceServers })   (SuperSBC's supersbc-room.js)
    await client.telephony.rooms.mute(room.room_id, "alice")
    await client.telephony.rooms.end(room.room_id)

Rooms are off by default: ask Unpod to switch them on for your org, or every
request raises :class:`TelephonyAPIError` 403 ``rooms_disabled`` (403
``call_api_disabled`` while the call API itself is off). A call's answer URL
can also put the call into a room: ``Response().multi_party_call("standup")``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from unpod.management._http import AsyncHTTPClient, unwrap_data
from unpod.telephony.calls import _call, _idempotency_headers, _path

Role = Literal["speaker", "listener"]


# ── models ───────────────────────────────────────────────────────────────────


class RoomMember(BaseModel):
    """One member of a room."""

    model_config = ConfigDict(extra="allow")

    id: str
    kind: str = ""
    role: str = "speaker"
    muted: bool = False
    held: bool = False


class Room(BaseModel):
    """A room and its members."""

    model_config = ConfigDict(extra="allow")

    room_id: str
    org_id: str | None = None
    name: str | None = None
    mode: str | None = None
    members: list[RoomMember] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)


class RoomMemberAdded(BaseModel):
    """The answer to adding a phone or bot member."""

    model_config = ConfigDict(extra="allow")

    room_id: str
    member_id: str
    kind: str
    role: str | None = None
    call_id: str | None = None
    """Phone member: the call being dialled (it joins when answered)."""
    stream_id: str | None = None
    """Bot member: its WebSocket stream."""
    status: str | None = None


class RoomToken(BaseModel):
    """A browser join token. Give ``token``, ``ice_servers`` and ``join_url`` to
    the browser page; it joins with ``joinRoom({joinUrl, token, iceServers})``."""

    model_config = ConfigDict(extra="allow")

    token: str
    room_id: str
    member_id: str
    role: str = "speaker"
    expires_at: int | None = None
    ice_servers: list[dict[str, Any]] = Field(default_factory=list)
    join_url: str = ""


class RoomRecording(BaseModel):
    """A room recording started or stopping (files arrive in recording storage)."""

    model_config = ConfigDict(extra="allow")

    room_id: str
    recording_id: str
    per_participant: bool | None = None
    status: str | None = None


def _drop_none(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


# ── resource ─────────────────────────────────────────────────────────────────


class RoomsResource:
    """``client.telephony.rooms``: create rooms and manage their members."""

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http

    async def create(
        self,
        *,
        name: str | None = None,
        max_members: int | None = None,
        webinar_speakers: int | None = None,
        empty_timeout_secs: int | None = None,
        mode: Literal["conference", "webinar"] | None = None,
    ) -> Room:
        """Create a room. ``name`` (unique per org while the room lives) lets you
        find it again, and an answer URL join it with ``multi_party_call(name)``.

        ``max_members`` / ``webinar_speakers`` may only lower your org's limits;
        ``mode`` must be your org's mode (default). ``empty_timeout_secs``: an
        empty room ends after this long (1-3600, default 60).
        """
        body = _drop_none(
            {
                "name": name,
                "max_members": max_members,
                "webinar_speakers": webinar_speakers,
                "empty_timeout_secs": empty_timeout_secs,
                "mode": mode,
            }
        )
        resp = await _call(self._http.post(_path("create_room"), json=body))
        return Room(**unwrap_data(resp))

    async def list(self, *, name: str | None = None) -> list[Room]:
        """Your org's live rooms (``name`` filters to that one)."""
        params = {"name": name} if name else None
        resp = await _call(self._http.get(_path("list_rooms"), params=params))
        data = unwrap_data(resp)
        rooms = data.get("rooms", []) if isinstance(data, dict) else data
        return [Room(**r) for r in rooms or []]

    async def get(self, room_id: str) -> Room:
        """One room with its members."""
        resp = await _call(self._http.get(_path("get_room", room_id=room_id)))
        return Room(**unwrap_data(resp))

    async def end(self, room_id: str) -> None:
        """End the room: phone members are hung up, browsers and bots disconnected."""
        await _call(self._http.delete(_path("end_room", room_id=room_id)))

    async def add_phone(
        self,
        room_id: str,
        from_: str,
        to: str,
        *,
        member_id: str | None = None,
        role: Role | None = None,
        ring_timeout: int | None = None,
        status_callback_url: str | None = None,
        status_callback_method: Literal["POST", "GET"] | None = None,
        metadata: Mapping[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> RoomMemberAdded:
        """Dial ``to`` from your number ``from_``; the call joins the room when
        answered (a busy or unanswered number never joins). ``member_id``
        defaults to the call id. Same limits and call record as a normal call.
        """
        body = _drop_none(
            {
                "kind": "sip",
                "from": from_,
                "to": to,
                "member_id": member_id,
                "role": role,
                "ring_timeout": ring_timeout,
                "status_callback_url": status_callback_url,
                "status_callback_method": status_callback_method,
                "metadata": dict(metadata) if metadata else None,
            }
        )
        resp = await _call(
            self._http.post(
                _path("add_member", room_id=room_id),
                json=body,
                headers=_idempotency_headers(idempotency_key),
            )
        )
        return RoomMemberAdded(**unwrap_data(resp))

    async def add_bot(
        self,
        room_id: str,
        url: str,
        *,
        member_id: str | None = None,
        role: Role | None = None,
        content_type: str | None = None,
        extra_headers: str | None = None,
    ) -> RoomMemberAdded:
        """Connect an AI bot at ``url`` (a public ``wss://``/``ws://`` URL, the
        same protocol as a call's ``<Stream>``) as a member. A ``listener`` bot
        only hears the room (recording, transcription). The upgrade is signed
        with your org's webhook secret (``X-Unpod-Signature``)."""
        body = _drop_none(
            {
                "kind": "stream",
                "url": url,
                "member_id": member_id,
                "role": role,
                "content_type": content_type,
                "extra_headers": extra_headers,
            }
        )
        resp = await _call(
            self._http.post(_path("add_member", room_id=room_id), json=body)
        )
        return RoomMemberAdded(**unwrap_data(resp))

    async def remove_member(self, room_id: str, member_id: str) -> None:
        """Remove a member (a phone member is hung up)."""
        await _call(
            self._http.delete(
                _path("remove_member", room_id=room_id, member_id=member_id)
            )
        )

    async def mute(self, room_id: str, member_id: str, muted: bool = True) -> None:
        """Mute a member: it still hears the room, nobody hears it."""
        await _call(
            self._http.post(
                _path("mute_member", room_id=room_id, member_id=member_id),
                json={"muted": muted},
            )
        )

    async def unmute(self, room_id: str, member_id: str) -> None:
        """Undo :meth:`mute`."""
        await self.mute(room_id, member_id, False)

    async def hold(self, room_id: str, member_id: str, held: bool = True) -> None:
        """Hold a member: it neither hears nor is heard until :meth:`unhold`."""
        await _call(
            self._http.post(
                _path("hold_member", room_id=room_id, member_id=member_id),
                json={"held": held},
            )
        )

    async def unhold(self, room_id: str, member_id: str) -> None:
        """Undo :meth:`hold`."""
        await self.hold(room_id, member_id, False)

    async def set_role(self, room_id: str, member_id: str, role: Role) -> None:
        """Make a member a ``speaker`` or a ``listener`` (a webinar has 1-2
        speaker slots: a full room answers 409)."""
        await _call(
            self._http.post(
                _path("set_member_role", room_id=room_id, member_id=member_id),
                json={"role": role},
            )
        )

    async def create_token(
        self,
        room_id: str,
        member_id: str,
        *,
        role: Role | None = None,
        ttl_secs: int | None = None,
    ) -> RoomToken:
        """A browser join token for ``member_id`` (valid ``ttl_secs``, 10-3600,
        default 300). Includes the browser's TURN servers and Unpod's
        ``join_url``."""
        body = _drop_none({"member_id": member_id, "role": role, "ttl_secs": ttl_secs})
        resp = await _call(
            self._http.post(_path("create_room_token", room_id=room_id), json=body)
        )
        return RoomToken(**unwrap_data(resp))

    async def start_recording(
        self, room_id: str, *, per_participant: bool = False
    ) -> RoomRecording:
        """Record the room mix (and one track per member with ``per_participant``)."""
        resp = await _call(
            self._http.post(
                _path("start_room_recording", room_id=room_id),
                json={"per_participant": per_participant},
            )
        )
        return RoomRecording(**unwrap_data(resp))

    async def stop_recording(self, room_id: str) -> None:
        """Stop the room recording (files are finalized and stored)."""
        await _call(self._http.delete(_path("stop_room_recording", room_id=room_id)))


__all__ = [
    "Room",
    "RoomMember",
    "RoomMemberAdded",
    "RoomRecording",
    "RoomToken",
    "RoomsResource",
]
