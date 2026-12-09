"""Tests for finished-call records: ``client.telephony.records`` (SIP-976).

Field names follow Exotel's call details: per-leg ``status`` /
``on_call_duration_secs``, ``conversation_duration_secs``, ``parent_call_id``.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from tests.test_telephony_calls import _FakeHTTP
from unpod.telephony import (
    CallRecord,
    TelephonyAPIError,
    TelephonyCall,
    TelephonyNamespace,
)
from unpod.telephony.records import RECORDS_PATH

ROW = {
    "id": 7,
    "call_id": "call-a",
    "call_status": "completed",
    "call_duration": 65.0,
    "source_number": "+918069760248",
    "destination_number": "+919800000001",
    "bridged_with": "call-b",
    "parent_call_id": None,
    "conversation_duration_secs": 40,
    "legs": [
        {
            "leg_id": "call-a-callee",
            "role": "callee",
            "from": "+918069760248",
            "to": "+919800000001",
            "status": "completed",
            "answered_by": None,
            "on_call_duration_secs": 60,
            "sip_code": None,
        },
        {
            "leg_id": "call-b",
            "role": "callee",
            "to": "+919800000002",
            "status": "busy",
            "on_call_duration_secs": None,
            "sip_code": 486,
        },
    ],
}
PAGE = {
    "message": "Call logs fetched successfully",
    "status_code": 200,
    "count": 1,
    "data": [ROW],
}


@pytest.mark.anyio
async def test_list_sends_filters_and_parses_legs():
    http = _FakeHTTP({("GET", RECORDS_PATH): PAGE})
    page = await TelephonyNamespace(http).records.list(
        start_time=datetime(2026, 12, 9, 0, 0, 0),
        call_status="completed",
        page_size=50,
    )
    assert http.calls == [
        (
            "GET",
            RECORDS_PATH,
            {
                "start_time": "09-12-2026 00:00:00",
                "call_status": "completed",
                "page_size": 50,
            },
            None,
        )
    ]
    assert page.count == 1
    rec = page.items[0]
    assert (
        rec.call_id,
        rec.bridged_with,
        rec.parent_call_id,
        rec.conversation_duration_secs,
    ) == (
        "call-a",
        "call-b",
        None,
        40,
    )
    assert [
        (leg.leg_id, leg.status, leg.on_call_duration_secs) for leg in rec.legs
    ] == [
        ("call-a-callee", "completed", 60),
        ("call-b", "busy", None),
    ]
    assert rec.legs[0].from_ == "+918069760248"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "label,rows,found",
    [
        ("exact call id", [ROW], True),
        ("substring match only", [{**ROW, "call_id": "call-a-other"}], False),
        ("nothing yet", [], False),
    ],
)
async def test_get_returns_the_exact_call_or_404(label, rows, found):
    http = _FakeHTTP(
        {("GET", RECORDS_PATH): {**PAGE, "count": len(rows), "data": rows}}
    )
    records = TelephonyNamespace(http).records
    if found:
        rec = await records.get("call-a")
        assert isinstance(rec, CallRecord) and rec.call_id == "call-a", label
    else:
        with pytest.raises(TelephonyAPIError) as err:
            await records.get("call-a")
        assert (err.value.status_code, err.value.code) == (404, "not_found"), label
    assert http.calls[0][2] == {"call_id": "call-a"}, label


@pytest.mark.anyio
async def test_old_record_without_legs():
    old = {
        k: v
        for k, v in ROW.items()
        if k
        not in ("legs", "bridged_with", "parent_call_id", "conversation_duration_secs")
    }
    http = _FakeHTTP({("GET", RECORDS_PATH): {**PAGE, "data": [old]}})
    rec = (await TelephonyNamespace(http).records.list()).items[0]
    assert (
        rec.legs,
        rec.bridged_with,
        rec.parent_call_id,
        rec.conversation_duration_secs,
    ) == ([], None, None, None)


def test_live_call_shows_bridge_and_parent():
    call = TelephonyCall(
        call_id="call-b", bridged_with="call-a", parent_call_id="call-a"
    )
    assert (call.bridged_with, call.parent_call_id) == ("call-a", "call-a")
    assert TelephonyCall(call_id="c").parent_call_id is None


def test_blocking_client_has_rooms_and_records():
    from unpod.client import _SyncTelephonyNamespace

    ns = _SyncTelephonyNamespace(TelephonyNamespace(_FakeHTTP()))
    assert hasattr(ns, "rooms") and hasattr(ns, "records")
