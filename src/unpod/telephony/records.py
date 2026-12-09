"""Records of finished calls: ``client.telephony.records``.

A call's record after it ends, with every leg (party) of the call and how the
call is linked to another one. Field names follow Exotel's call details:

- ``legs[].leg_id``                the leg's id (``<call_id>-callee``, or a participant's call id)
- ``legs[].status``                ``completed`` / ``busy`` / ``no-answer`` / ``canceled`` / ``failed``
- ``legs[].on_call_duration_secs`` seconds the leg was answered (Exotel ``OnCallDuration``)
- ``conversation_duration_secs``   seconds the parties were connected (Exotel ``ConversationDuration``)
- ``parent_call_id``               on a participant, the call it was added to (Exotel ``ParentCallSid``)
- ``bridged_with``                 the other call of a bridge

Example::

    rec = await client.telephony.records.get(call_id)
    for leg in rec.legs:
        print(leg.leg_id, leg.status, leg.on_call_duration_secs)

Records reach Unpod within about 5 minutes of the call's end.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from unpod.management._http import AsyncHTTPClient
from unpod.telephony.calls import TelephonyAPIError, _call

RECORDS_PATH = "/cdr/"
# The ``/cdr/`` route's date filter format.
_DATE_FMT = "%d-%m-%Y %H:%M:%S"


class RecordLeg(BaseModel):
    """One leg (party) of a finished call."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    leg_id: str
    role: str | None = None
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None
    status: str | None = None  # completed, busy, no-answer, canceled, failed
    answered_by: str | None = None
    on_call_duration_secs: int | None = None
    initiated_at: str | None = None
    answered_at: str | None = None
    hangup_at: str | None = None
    hangup_cause: str | None = None
    sip_code: int | None = None


class CallRecord(BaseModel):
    """A finished call (``GET /api/v2/platform/cdr/``)."""

    model_config = ConfigDict(extra="allow")

    id: int | None = None
    call_id: str | None = None
    call_status: str | None = None
    end_reason: str | None = None
    call_type: str | None = None
    bridge: dict[str, Any] | None = None
    creation_time: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    call_duration: float | None = None
    source_number: str | None = None
    destination_number: str | None = None
    failure_source: str | None = None
    sip_cause: str | None = None
    legs: list[RecordLeg] = Field(default_factory=list)
    parent_call_id: str | None = None
    bridged_with: str | None = None
    conversation_duration_secs: int | None = None


class CallRecordPage(BaseModel):
    """One page of :meth:`RecordsResource.list`."""

    model_config = ConfigDict(extra="allow")

    count: int = 0
    items: list[CallRecord] = Field(default_factory=list)


def _when(value: datetime | str | None) -> str | None:
    if value is None or isinstance(value, str):
        return value
    return value.strftime(_DATE_FMT)


class RecordsResource:
    """``client.telephony.records``: list and fetch finished calls."""

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http

    async def list(
        self,
        *,
        start_time: datetime | str | None = None,
        end_time: datetime | str | None = None,
        call_id: str | None = None,
        call_status: str | None = None,
        source_number: str | None = None,
        destination_number: str | None = None,
        page: int | None = None,
        page_size: int | None = None,
    ) -> CallRecordPage:
        """Finished calls, newest first. ``start_time`` / ``end_time`` filter by
        day (a ``datetime``, or a ``DD-MM-YYYY HH:MM:SS`` string); ``page_size``
        at most 100."""
        query = {
            "start_time": _when(start_time),
            "end_time": _when(end_time),
            "call_id": call_id,
            "call_status": call_status,
            "source_number": source_number,
            "destination_number": destination_number,
            "page": page,
            "page_size": page_size,
        }
        params = {k: v for k, v in query.items() if v is not None}
        resp = await _call(self._http.get(RECORDS_PATH, params=params or None))
        body = resp if isinstance(resp, dict) else {"data": resp or []}
        items = [CallRecord(**row) for row in (body.get("data") or [])]
        return CallRecordPage(count=int(body.get("count") or len(items)), items=items)

    async def get(self, call_id: str) -> CallRecord:
        """The record of the call ``call_id`` (as returned by ``calls.create``).
        Raises :class:`TelephonyAPIError` (404) while the record is not in yet."""
        page = await self.list(call_id=call_id)
        for rec in page.items:
            if rec.call_id == call_id:
                return rec
        raise TelephonyAPIError(
            404,
            "not_found",
            "call record not found (records arrive within about 5 min of the call's end)",
        )


__all__ = [
    "RECORDS_PATH",
    "CallRecord",
    "CallRecordPage",
    "RecordLeg",
    "RecordsResource",
]
