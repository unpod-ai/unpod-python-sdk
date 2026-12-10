"""``client.telephony.applications`` and ``numbers.attach(application_id=...)``.

Fixtures use the real wire shape: the backend wraps every response as
``{"status_code", "message", "data"}`` and a list adds ``count``. Nothing here
talks to a server.
"""

from __future__ import annotations

import pytest

from unpod.management._auth import TokenAuth
from unpod.management._http import AsyncHTTPClient
from unpod.telephony import (
    Application,
    ApplicationList,
    ApplicationNumbersResult,
    NumberResult,
    TelephonyNamespace,
)

APPS = "/telephony/applications/"

ROW = {
    "id": 12,
    "name": "Support line",
    "is_default_number_app": False,
    "is_default_endpoint_app": False,
    "is_public_uri": False,
    "answer_url": "https://example.com/answer",
    "answer_method": "POST",
    "hangup_url": "https://example.com/hangup",
    "hangup_method": "POST",
    "fallback_answer_url": "",
    "fallback_method": "POST",
    "subaccount": "",
    "numbers_count": 1,
    "linked_numbers": ["+918069760249"],
    "created_at": "2026-12-02T09:15:00Z",
    "updated_at": "2026-12-02T09:15:00Z",
}


def _env(data, **extra):
    return {"status_code": 200, "message": "Success", **extra, "data": data}


class _FakeHTTP:
    """Records every call; answers from a canned ``(verb, path)`` table."""

    def __init__(self, responses: dict | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[tuple] = []

    def _answer(self, verb, path):
        return self.responses.get((verb, path), _env(ROW))

    async def get(self, path, params=None):
        self.calls.append(("GET", path, params))
        return self._answer("GET", path)

    async def post(self, path, json=None):
        self.calls.append(("POST", path, json))
        return self._answer("POST", path)

    async def patch(self, path, json=None):
        self.calls.append(("PATCH", path, json))
        return self._answer("PATCH", path)

    async def delete(self, path):
        self.calls.append(("DELETE", path, None))

    async def delete_json(self, path, json):
        self.calls.append(("DELETE", path, json))
        return self._answer("DELETE", path)


def _ns(responses=None):
    http = _FakeHTTP(responses)
    return TelephonyNamespace(http), http


# ── create ───────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_create_sends_only_what_was_named_and_parses_the_object():
    ns, http = _ns({("POST", APPS): _env(ROW)})
    app = await ns.applications.create(
        "  Support line ",
        answer_url="https://example.com/answer",
        hangup_url="https://example.com/hangup",
        hangup_method="post",
    )
    assert isinstance(app, Application)
    assert (app.id, app.name, app.linked_numbers) == (
        12,
        "Support line",
        ["+918069760249"],
    )
    assert http.calls == [
        (
            "POST",
            APPS,
            {
                "name": "Support line",  # trimmed
                "answer_url": "https://example.com/answer",
                "hangup_url": "https://example.com/hangup",
                "hangup_method": "POST",  # upper-cased
            },
        )
    ]


@pytest.mark.anyio
async def test_create_forwards_flags_and_subaccount():
    ns, http = _ns()
    await ns.applications.create(
        "x",
        is_default_number_app=True,
        is_default_endpoint_app=False,
        is_public_uri=True,
        subaccount="sub-1",
    )
    assert http.calls[0][2] == {
        "name": "x",
        "is_default_number_app": True,
        "is_default_endpoint_app": False,  # an explicit False is sent, not dropped
        "is_public_uri": True,
        "subaccount": "sub-1",
    }


@pytest.mark.anyio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": "  "},
        {"name": "x" * 256},
        {"name": "x", "answer_url": "ftp://example.com"},
        {"name": "x", "hangup_url": "javascript:alert(1)"},
        {"name": "x", "fallback_answer_url": "example.com/no-scheme"},
        {"name": "x", "answer_method": "PUT"},
        {"name": "x", "fallback_method": "DELETE"},
        {"name": "x", "answer_url": "https://e.example/" + "a" * 2100},
        {"name": "x", "subaccount": "s" * 101},
    ],
)
async def test_create_refuses_bad_input_before_any_request(kwargs):
    ns, http = _ns()
    name = kwargs.pop("name")
    with pytest.raises(ValueError):
        await ns.applications.create(name, **kwargs)
    assert http.calls == []


# ── list / get ───────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_list_sends_filters_and_reads_the_total_from_count():
    ns, http = _ns(
        {("GET", APPS): _env([ROW, {**ROW, "id": 13, "name": "Sales"}], count=25)}
    )
    page = await ns.applications.list(search="s", page=2, page_size=2)
    assert isinstance(page, ApplicationList)
    assert [a.id for a in page] == [12, 13] and len(page) == 2
    assert (page.total, page.page, page.page_size) == (25, 2, 2)
    assert http.calls == [("GET", APPS, {"search": "s", "page": "2", "page_size": "2"})]


@pytest.mark.anyio
async def test_list_with_no_filters_sends_no_params():
    ns, http = _ns({("GET", APPS): _env([], count=0)})
    page = await ns.applications.list()
    assert page.items == [] and page.total == 0
    assert http.calls == [("GET", APPS, None)]


@pytest.mark.anyio
@pytest.mark.parametrize("kwargs", [{"page": 0}, {"page_size": 0}, {"page_size": 101}])
async def test_list_refuses_bad_paging(kwargs):
    ns, http = _ns()
    with pytest.raises(ValueError):
        await ns.applications.list(**kwargs)
    assert http.calls == []


@pytest.mark.anyio
async def test_get_reads_one_application_by_int_or_str_id():
    ns, http = _ns()
    assert (await ns.applications.get(12)).id == 12
    await ns.applications.get("12")
    assert [c[:2] for c in http.calls] == [("GET", f"{APPS}12/"), ("GET", f"{APPS}12/")]


# ── update / delete ──────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_update_is_a_patch_of_only_the_named_fields():
    ns, http = _ns()
    await ns.applications.update(
        12, hangup_url="https://example.com/bye", answer_method="get"
    )
    assert http.calls == [
        (
            "PATCH",
            f"{APPS}12/",
            {"hangup_url": "https://example.com/bye", "answer_method": "GET"},
        )
    ]


@pytest.mark.anyio
async def test_update_can_clear_a_url_with_an_empty_string():
    ns, http = _ns()
    await ns.applications.update(12, fallback_answer_url="")
    assert http.calls[0][2] == {"fallback_answer_url": ""}


@pytest.mark.anyio
async def test_update_with_nothing_to_change_is_refused():
    ns, http = _ns()
    with pytest.raises(ValueError):
        await ns.applications.update(12)
    assert http.calls == []


@pytest.mark.anyio
async def test_delete_sends_a_delete_and_returns_nothing():
    ns, http = _ns()
    assert await ns.applications.delete(12) is None
    assert http.calls == [("DELETE", f"{APPS}12/", None)]


# ── numbers: list, connect, disconnect ───────────────────────────────────────


@pytest.mark.anyio
async def test_numbers_lists_the_connected_e164_numbers():
    ns, http = _ns(
        {("GET", f"{APPS}12/numbers/"): _env({"numbers": ["+918069760249"]})}
    )
    assert await ns.applications.numbers(12) == ["+918069760249"]


@pytest.mark.anyio
async def test_connect_reports_each_number_on_its_own():
    answer = _env(
        {
            "numbers": [
                {"number": "+918069760249", "ok": True, "result": "linked"},
                {"number": "+910000000000", "ok": False, "result": "not_found"},
            ]
        }
    )
    ns, http = _ns({("POST", f"{APPS}12/numbers/"): answer})
    res = await ns.applications.connect(12, ["+918069760249", "+910000000000"])
    assert isinstance(res, ApplicationNumbersResult)
    assert [(n.number, n.ok, n.result) for n in res.numbers] == [
        ("+918069760249", True, "linked"),
        ("+910000000000", False, "not_found"),
    ]
    assert http.calls == [
        ("POST", f"{APPS}12/numbers/", {"numbers": ["+918069760249", "+910000000000"]})
    ]


@pytest.mark.anyio
async def test_connect_treats_a_bare_string_as_one_number_not_characters():
    ns, http = _ns({("POST", f"{APPS}12/numbers/"): _env({"numbers": []})})
    await ns.applications.connect(12, "+918069760249")
    assert http.calls[0][2] == {"numbers": ["+918069760249"]}


@pytest.mark.anyio
@pytest.mark.parametrize("numbers", [[], "", ["+91", " "], [None]])
async def test_connect_and_disconnect_refuse_empty_or_blank_numbers(numbers):
    ns, http = _ns()
    with pytest.raises(ValueError):
        await ns.applications.connect(12, numbers)
    with pytest.raises(ValueError):
        await ns.applications.disconnect(12, numbers)
    assert http.calls == []


@pytest.mark.anyio
async def test_disconnect_is_a_delete_with_a_json_body():
    answer = _env(
        {"numbers": [{"number": "+918069760249", "ok": True, "result": "unlinked"}]}
    )
    ns, http = _ns({("DELETE", f"{APPS}12/numbers/"): answer})
    res = await ns.applications.disconnect(12, "+918069760249")
    assert res.numbers[0].result == "unlinked"
    assert http.calls == [
        ("DELETE", f"{APPS}12/numbers/", {"numbers": ["+918069760249"]})
    ]


# ── numbers.attach(application_id=...) ───────────────────────────────────────

ATTACH = "/telephony/numbers/attach/"
ATTACHED = _env(
    {
        "agent_id": None,
        "numbers": [
            {
                "number_id": 269,
                "number": "+918069760249",
                "connection_state": "NOT_LINKED",
                "agent_id": None,
                "kind": "application",
                "application_id": 12,
                "ok": True,
            }
        ],
    }
)


@pytest.mark.anyio
async def test_attach_with_application_id_sends_the_application_type():
    ns, http = _ns({("POST", ATTACH): ATTACHED})
    res = await ns.numbers.attach("+918069760249", application_id=12)
    assert http.calls == [
        (
            "POST",
            ATTACH,
            {
                "numbers": ["+918069760249"],
                "attach_type": "application",
                "application_id": 12,
            },
        )
    ]
    item = res.numbers[0]
    assert (item.ok, item.kind, item.application_id) == (True, "application", 12)


@pytest.mark.anyio
async def test_attach_accepts_the_explicit_application_type_too():
    ns, http = _ns({("POST", ATTACH): ATTACHED})
    await ns.numbers.attach(
        ["+918069760249"], attach_type="application", application_id=12
    )
    assert http.calls[0][2]["attach_type"] == "application"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"attach_type": "application"},  # no application_id
        {"application_id": 12, "attach_type": "agent"},
        {"application_id": 12, "attach_type": "human_call"},
        {"application_id": 12, "agent_id": "a1"},
        {"application_id": 12, "pipe_id": "PIPE_1"},
    ],
)
async def test_attach_refuses_a_bad_application_combination_before_any_request(kwargs):
    ns, http = _ns({("POST", ATTACH): ATTACHED})
    with pytest.raises(ValueError):
        await ns.numbers.attach("+918069760249", **kwargs)
    assert http.calls == []


@pytest.mark.anyio
async def test_attach_without_an_application_is_unchanged():
    ns, http = _ns({("POST", ATTACH): _env({"agent_id": "a1", "numbers": []})})
    await ns.numbers.attach("+918069760249", agent_id="a1")
    assert http.calls == [
        ("POST", ATTACH, {"numbers": ["+918069760249"], "agent_id": "a1"})
    ]


def test_the_per_number_result_reads_kind_and_application_id():
    item = NumberResult(
        number_id=1, number="+91", kind="application", application_id=12, ok=True
    )
    assert (item.kind, item.application_id) == ("application", 12)
    assert NumberResult(number_id=1).application_id is None


# ── wiring ───────────────────────────────────────────────────────────────────


def test_the_namespace_and_the_sync_facade_expose_applications():
    from unpod.client import _SyncTelephonyNamespace

    ns, _ = _ns()
    assert hasattr(ns.applications, "create") and hasattr(ns.applications, "connect")
    assert hasattr(_SyncTelephonyNamespace(ns).applications, "list")


def test_application_routes_sit_under_the_v2_platform_base():
    """The path is relative to the telephony base, so httpx joins it to /api/v2/platform."""
    import httpx

    base = "https://h.example/api/v2/platform"
    http = AsyncHTTPClient(auth=TokenAuth(token="t", org_handle="acme"), base_url=base)
    client = httpx.AsyncClient(base_url=base)
    for path, expected in (
        (APPS, "https://h.example/api/v2/platform/telephony/applications/"),
        (
            f"{APPS}12/numbers/",
            "https://h.example/api/v2/platform/telephony/applications/12/numbers/",
        ),
    ):
        assert str(client.build_request("GET", http._url(path)).url) == expected


# ── ids are checked before any request (UNPOD-1126) ──────────────────────────


@pytest.mark.anyio
@pytest.mark.parametrize("bad", ["abc", "", None, 0, -3, True])
async def test_application_id_must_be_a_whole_number_before_any_request(bad):
    ns, http = _ns()
    with pytest.raises(ValueError, match="application_id"):
        await ns.applications.get(bad)


@pytest.mark.anyio
async def test_application_id_accepts_a_numeric_string():
    ns, http = _ns({("GET", APPS + "12/"): _env(ROW)})
    app = await ns.applications.get("12")
    assert app.id == 12
