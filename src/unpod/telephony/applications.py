"""Telephony applications: ``client.telephony.applications``.

An application stores where an organization's calls are answered and where
call-ended events go: an answer URL, a hangup URL and a fallback answer URL,
each with an HTTP method. Connect an application to numbers and their calls
use those URLs.

Quick start::

    from unpod import Client

    with Client() as client:
        app = client.telephony.applications.create(
            "Support line",
            answer_url="https://example.com/answer",
            hangup_url="https://example.com/hangup",
        )
        res = client.telephony.applications.connect(app.id, ["+919876543210"])
        print(res.numbers[0].result)   # "linked"

Rules worth knowing:

- Application names are unique inside your organization, ignoring case.
- Answer, hangup and fallback URLs must be ``http`` or ``https``. The methods
  are ``"GET"`` or ``"POST"`` (``"POST"`` when you do not name one).
- The fallback answer URL is stored but the call platform does not use it yet.
- ``is_default_number_app`` and ``is_default_endpoint_app`` mark one application
  per organization (setting one turns it off on the others). They do not connect
  numbers by themselves.
- Editing an application's answer or hangup URL moves every connected number to
  the new URLs. Deleting an application disconnects its numbers first.
- A number belongs to one application at a time: connecting it to another one
  moves it.

Errors: a request the server rejects raises ``httpx.HTTPStatusError``; the
reason is in ``e.response.text`` (a 400 lists the bad fields under ``data``).
Connecting and disconnecting numbers is partial-success: read ``ok`` and
``result`` on every item, never only the status.

Auth: like the rest of ``client.telephony``, these routes are org-scoped and take
``TokenAuth`` (``UNPOD_PLATFORM_TOKEN`` + ``UNPOD_ORG_HANDLE``) or ``JWTAuth``. A
Bearer ``UNPOD_API_KEY`` alone is refused.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from unpod.management._http import AsyncHTTPClient, unwrap_data

#: backend-core v2 platform route, relative to the telephony base ``<host>/api/v2/platform``
#: like every other ``client.telephony`` call. (The dev app's v1 route takes only a JWT.)
_APPLICATIONS = "/telephony/applications/"

_METHODS = ("GET", "POST")
_MAX_URL = 2048
_MAX_NAME = 255
_MAX_SUBACCOUNT = 100


# ── models ───────────────────────────────────────────────────────────────────


class Application(BaseModel):
    """One telephony application.

    ``linked_numbers`` (E.164) and ``numbers_count`` are read-only: they change
    only through :meth:`ApplicationsResource.connect` and ``disconnect``.
    """

    model_config = ConfigDict(extra="allow")

    id: int
    name: str
    is_default_number_app: bool = False
    is_default_endpoint_app: bool = False
    is_public_uri: bool = False
    answer_url: str = ""
    answer_method: str = "POST"
    hangup_url: str = ""
    hangup_method: str = "POST"
    fallback_answer_url: str = ""  # stored; the call platform does not use it yet
    fallback_method: str = "POST"
    subaccount: str = ""
    numbers_count: int = 0
    linked_numbers: list[str] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None


class ApplicationList(BaseModel):
    """One page of :meth:`ApplicationsResource.list`, newest first.

    ``total`` is the count across all pages, so ``len(items)`` can be smaller.
    """

    model_config = ConfigDict(extra="allow")

    items: list[Application] = Field(default_factory=list)
    page: int | None = None
    page_size: int | None = None
    total: int | None = None

    def __iter__(self):  # type: ignore[override]
        return iter(self.items)

    def __len__(self) -> int:
        return len(self.items)


class ApplicationNumberResult(BaseModel):
    """Outcome for one number of a connect or disconnect.

    ``result`` is, for ``connect``: ``"linked"`` (the application's URLs are on
    the number), ``"queued"`` (connected, but the update to the call platform
    failed and is retried automatically) or ``"not_found"`` (not one of your
    attached numbers). For ``disconnect``: ``"unlinked"``,
    ``"not_linked_to_this_application"`` or ``"not_found"``.
    """

    model_config = ConfigDict(extra="allow")

    number: str
    ok: bool = False
    result: str | None = None


class ApplicationNumbersResult(BaseModel):
    """Per-number outcomes of a connect or disconnect."""

    model_config = ConfigDict(extra="allow")

    numbers: list[ApplicationNumberResult] = Field(default_factory=list)


# ── validation (client-side; the server checks again) ────────────────────────


def _check_url(field: str, value: str) -> str:
    if not isinstance(value, str) or len(value) > _MAX_URL:
        raise ValueError(f"{field} must be a string of at most {_MAX_URL} characters")
    if value and not value.lower().startswith(("http://", "https://")):
        raise ValueError(f"{field} must be an http:// or https:// URL")
    return value


def _check_method(field: str, value: str) -> str:
    method = str(value).upper() if isinstance(value, str) else value
    if method not in _METHODS:
        raise ValueError(f"{field} must be 'GET' or 'POST'")
    return method  # type: ignore[return-value]


def _as_list(numbers: str | Sequence[str]) -> list[str]:
    """One E.164 number or a sequence of them, never iterated character by character."""
    items = [numbers] if isinstance(numbers, str) else list(numbers)
    if not items or not all(isinstance(n, str) and n.strip() for n in items):
        raise ValueError("numbers must be one E.164 number or a non-empty list of them")
    return items


def _body(
    *,
    name: str | None,
    answer_url: str | None,
    answer_method: str | None,
    hangup_url: str | None,
    hangup_method: str | None,
    fallback_answer_url: str | None,
    fallback_method: str | None,
    is_default_number_app: bool | None,
    is_default_endpoint_app: bool | None,
    is_public_uri: bool | None,
    subaccount: str | None,
) -> dict[str, Any]:
    """The request body: only what was set, so an update never overwrites a field it did not name."""
    body: dict[str, Any] = {}
    if name is not None:
        name = name.strip()
        if not name or len(name) > _MAX_NAME:
            raise ValueError(f"name must be 1 to {_MAX_NAME} characters")
        body["name"] = name
    for field, value in (
        ("answer_url", answer_url),
        ("hangup_url", hangup_url),
        ("fallback_answer_url", fallback_answer_url),
    ):
        if value is not None:
            body[field] = _check_url(field, value)
    for field, value in (
        ("answer_method", answer_method),
        ("hangup_method", hangup_method),
        ("fallback_method", fallback_method),
    ):
        if value is not None:
            body[field] = _check_method(field, value)
    for field, flag in (
        ("is_default_number_app", is_default_number_app),
        ("is_default_endpoint_app", is_default_endpoint_app),
        ("is_public_uri", is_public_uri),
    ):
        if flag is not None:
            body[field] = bool(flag)
    if subaccount is not None:
        if len(subaccount) > _MAX_SUBACCOUNT:
            raise ValueError(f"subaccount must be at most {_MAX_SUBACCOUNT} characters")
        body["subaccount"] = subaccount
    return body


def _item(application_id: int | str) -> str:
    """The item URL; ``ValueError`` before any request when the id is not a whole number."""
    if isinstance(application_id, bool):
        raise ValueError(
            f"application_id must be a whole number, got {application_id!r}"
        )
    try:
        number = int(application_id)
    except (TypeError, ValueError):
        raise ValueError(
            f"application_id must be a whole number, got {application_id!r}"
        ) from None
    if number < 1:
        raise ValueError(
            f"application_id must be a whole number, got {application_id!r}"
        )
    return f"{_APPLICATIONS}{number}/"


# ── resource ─────────────────────────────────────────────────────────────────


class ApplicationsResource:
    """``client.telephony.applications``: create applications and connect them to numbers."""

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http

    async def create(
        self,
        name: str,
        *,
        answer_url: str | None = None,
        answer_method: str | None = None,
        hangup_url: str | None = None,
        hangup_method: str | None = None,
        fallback_answer_url: str | None = None,
        fallback_method: str | None = None,
        is_default_number_app: bool | None = None,
        is_default_endpoint_app: bool | None = None,
        is_public_uri: bool | None = None,
        subaccount: str | None = None,
    ) -> Application:
        """Create an application.

        Only ``name`` is required. A URL you leave out stays empty and a method
        you leave out is ``"POST"``. Keep ``application.id``: every other method
        takes it. A name already used in your organization is a 400.
        """
        if name is None:
            raise ValueError("name is required")
        body = _body(
            name=name,
            answer_url=answer_url,
            answer_method=answer_method,
            hangup_url=hangup_url,
            hangup_method=hangup_method,
            fallback_answer_url=fallback_answer_url,
            fallback_method=fallback_method,
            is_default_number_app=is_default_number_app,
            is_default_endpoint_app=is_default_endpoint_app,
            is_public_uri=is_public_uri,
            subaccount=subaccount,
        )
        resp = await self._http.post(_APPLICATIONS, json=body)
        return Application(**unwrap_data(resp))  # type: ignore[arg-type]

    async def list(
        self,
        *,
        search: str | None = None,
        page: int | None = None,
        page_size: int | None = None,
    ) -> ApplicationList:
        """List your organization's applications, newest first.

        ``search`` matches the name, ignoring case. ``page_size`` is at most 100
        (10 when you leave it out). A page past the end returns no items.
        """
        params: dict[str, str] = {}
        if search:
            params["search"] = search
        if page is not None:
            if page < 1:
                raise ValueError("page must be at least 1")
            params["page"] = str(page)
        if page_size is not None:
            if not 1 <= page_size <= 100:
                raise ValueError("page_size must be between 1 and 100")
            params["page_size"] = str(page_size)
        raw = await self._http.get(_APPLICATIONS, params=params or None)
        rows = unwrap_data(raw)
        total = raw.get("count") if isinstance(raw, dict) else None
        return ApplicationList(
            items=[Application(**row) for row in (rows or [])],  # type: ignore[arg-type]
            page=page,
            page_size=page_size,
            total=total,
        )

    async def get(self, application_id: int | str) -> Application:
        """One application. A 404 means it does not exist or belongs to another organization."""
        resp = await self._http.get(_item(application_id))
        return Application(**unwrap_data(resp))  # type: ignore[arg-type]

    async def update(
        self,
        application_id: int | str,
        *,
        name: str | None = None,
        answer_url: str | None = None,
        answer_method: str | None = None,
        hangup_url: str | None = None,
        hangup_method: str | None = None,
        fallback_answer_url: str | None = None,
        fallback_method: str | None = None,
        is_default_number_app: bool | None = None,
        is_default_endpoint_app: bool | None = None,
        is_public_uri: bool | None = None,
        subaccount: str | None = None,
    ) -> Application:
        """Change only the fields you name (a PATCH). Everything else keeps its value.

        Pass ``""`` for a URL to clear it. When the answer or hangup URL changes,
        the connected numbers follow a moment after the call returns.
        """
        body = _body(
            name=name,
            answer_url=answer_url,
            answer_method=answer_method,
            hangup_url=hangup_url,
            hangup_method=hangup_method,
            fallback_answer_url=fallback_answer_url,
            fallback_method=fallback_method,
            is_default_number_app=is_default_number_app,
            is_default_endpoint_app=is_default_endpoint_app,
            is_public_uri=is_public_uri,
            subaccount=subaccount,
        )
        if not body:
            raise ValueError("update needs at least one field to change")
        resp = await self._http.patch(_item(application_id), json=body)
        return Application(**unwrap_data(resp))  # type: ignore[arg-type]

    async def delete(self, application_id: int | str) -> None:
        """Delete an application. Its numbers are disconnected first."""
        await self._http.delete(_item(application_id))

    async def numbers(self, application_id: int | str) -> list[str]:
        """The E.164 numbers connected to this application."""
        resp = unwrap_data(await self._http.get(f"{_item(application_id)}numbers/"))
        return list((resp or {}).get("numbers", []))  # type: ignore[union-attr]

    async def connect(
        self, application_id: int | str, numbers: str | Sequence[str]
    ) -> ApplicationNumbersResult:
        """Connect numbers you already have attached to this application.

        Each number's calls then use the application's answer and hangup URLs,
        replacing any URL the number had before. The call is partial-success:
        check ``ok`` and ``result`` on every item. To attach a number that has no
        attachment yet and connect it in one step, use
        ``client.numbers.attach(numbers, "application", application_id=...)``.
        """
        resp = await self._http.post(
            f"{_item(application_id)}numbers/", json={"numbers": _as_list(numbers)}
        )
        return ApplicationNumbersResult(**unwrap_data(resp))  # type: ignore[arg-type]

    async def disconnect(
        self, application_id: int | str, numbers: str | Sequence[str]
    ) -> ApplicationNumbersResult:
        """Disconnect numbers from this application.

        Clears the number's answer and hangup URLs on the call platform. A number
        attached as type ``application`` is left with no inbound handling; any
        other number goes back to how it was routed before. Partial-success, like
        :meth:`connect`.
        """
        resp = await self._http.delete_json(
            f"{_item(application_id)}numbers/", json={"numbers": _as_list(numbers)}
        )
        return ApplicationNumbersResult(**unwrap_data(resp))  # type: ignore[arg-type]


__all__ = [
    "Application",
    "ApplicationList",
    "ApplicationNumberResult",
    "ApplicationNumbersResult",
    "ApplicationsResource",
]
