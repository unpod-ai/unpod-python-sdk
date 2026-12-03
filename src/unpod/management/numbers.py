"""Phone numbers resource."""

from __future__ import annotations

import warnings
from collections.abc import Sequence
from typing import Any

from unpod.management._auth import BearerAuth
from unpod.management._http import AsyncHTTPClient, unwrap_data
from unpod.models import Number
from unpod.telephony import ATTACH_TYPES

#: backend-core proxy route (addressed from the host root by ``_http._url``).
_NUMBERS = "/api/v2/platform/speech/v1/numbers"
#: supervoice-native route, relative to the ``<host>/platform`` base
#: (``platform/routers/numbers.py`` mounted under ``/v1``).
_SV_NUMBERS = "/v1/numbers"


def _is_direct(http: AsyncHTTPClient) -> bool:
    """Direct-to-supervoice mode: the client authenticates with ``BearerAuth``.

    Supervoice accepts only ``Authorization: Bearer <api_key>``; the
    backend-core proxy accepts only DRF ``Token`` / platform ``JWT`` (it
    rejects Bearer). So the auth strategy, not the base URL, names the plane.
    A custom ``Auth`` is treated as proxy mode.
    """
    return isinstance(getattr(http, "_auth", None), BearerAuth)


class NumberAgentResource:
    """``client.numbers.agent`` — which agent answers a number."""

    def __init__(self, http: AsyncHTTPClient) -> None:
        self._http = http

    async def change(
        self, number: str, agent_id: str, *, attach_type: str | None = None
    ) -> dict:
        """Move an attached number to another agent of your organization.

        ``number`` is the number id or its E.164. No detach needed; inbound
        calls follow the new agent. Only numbers already attached in your own
        organization can be moved — any other number is a 404; a free number
        you have not attached yet is a 409 ``not_attached`` (use ``attach``).

        ``attach_type`` is optional and defaults to the proxy's ``"pipeline"``
        (a supervoice agent). Pass ``attach_type="agent"`` to move the number
        back to a Pilot agent.

        **Direct-supervoice mode** (``BearerAuth``): sends
        ``PATCH /v1/numbers/{number_id}`` with ``{"agent_id": ...}``, which
        rebinds ``sv_numbers`` (and the agents' number back-reference) ONLY.
        Inbound routing moves only in proxy mode, because Django owns the
        dispatch rule; directly, inbound calls keep going where Django's rule
        sends them. An E.164 is resolved to the supervoice ``number_id`` via
        ``GET /v1/numbers`` (``LookupError`` when the project has no such
        number). There is no ``not_attached`` 409 and ``attach_type`` is
        ignored in this mode.
        """
        if _is_direct(self._http):
            number_id = number
            if number.startswith("+"):
                rows = unwrap_data(await self._http.get(_SV_NUMBERS))
                match = next(
                    (
                        r
                        for r in rows
                        if isinstance(r, dict) and r.get("number") == number
                    ),
                    None,
                )
                if match is None:
                    raise LookupError(f"number {number} not found in this project")
                number_id = str(match.get("number_id") or match.get("id"))
            return unwrap_data(  # type: ignore[return-value]
                await self._http.patch(
                    f"{_SV_NUMBERS}/{number_id}", json={"agent_id": agent_id}
                )
            )
        body: dict[str, str] = {"agent_id": agent_id}
        if number.startswith("+"):
            body["number"] = number
        if attach_type:
            body["attach_type"] = attach_type
        return unwrap_data(
            await self._http.put(f"{_NUMBERS}/{number}/attach", json=body)
        )  # type: ignore[return-value]


class NumbersResource:
    """Manage phone numbers synced from SIP trunks."""

    def __init__(self, http: AsyncHTTPClient, telephony: Any = None) -> None:
        self._http = http
        #: the platform-plane namespace that serves the type-based attach / detach
        self._telephony = telephony
        self.agent = NumberAgentResource(http)

    async def list(
        self,
        status: str | None = None,
        country: str | None = None,
        trunk_type: str | None = None,
    ) -> list[Number]:
        """List your organization's numbers, optionally filtered.

        Proxy mode reads ``speech/v1/numbers``; direct-supervoice mode reads
        ``GET /v1/numbers`` (supervoice names the status filter
        ``status_filter``).
        """
        direct = _is_direct(self._http)
        params: dict[str, str] = {}
        if status:
            params["status_filter" if direct else "status"] = status
        if country:
            params["country"] = country
        if trunk_type:
            params["trunk_type"] = trunk_type
        path = _SV_NUMBERS if direct else _NUMBERS
        resp = unwrap_data(await self._http.get(path, params=params or None))
        return [Number(**item) for item in resp]

    async def delete(self, number_id: str) -> None:
        """Remove the number from your organization's bridge and from every agent.

        Direct-supervoice mode deletes only the ``sv_numbers`` row
        (``DELETE /v1/numbers/{id}``); the bridge is Django's.
        """
        await self._http.delete(self._item(number_id))

    async def release(self, number_id: str) -> None:
        """Release a phone number (same route as ``delete``)."""
        await self._http.delete(self._item(number_id))

    def _item(self, number_id: str) -> str:
        base = _SV_NUMBERS if _is_direct(self._http) else _NUMBERS
        return f"{base}/{number_id}"

    async def sync(self) -> dict:
        """Sync numbers from LiveKit SIP trunks.

        Returns a summary dict: ``{"synced": int, "new": int}``. Unwrapped like
        every other method so direct and proxy responses parse identically.
        """
        resp = unwrap_data(await self._http.post(f"{_NUMBERS}/sync", json=None))
        return resp  # type: ignore[return-value]

    async def attach(
        self,
        numbers: str | Sequence[str] | None = None,
        type: str | None = None,
        number: str | None = None,
        *,
        agent_id: str | None = None,
        application_id: int | None = None,
        channels_count: int | None = None,
        product_id: str | None = None,
        bridge_slug: str | None = None,
        region: str | None = None,
        number_id: str | None = None,
    ) -> Any:
        """Attach numbers so calls to them are answered. The one way to attach.

        ``type`` says what answers the numbers:

        - ``"agent"``: your supervoice agent. Pass ``agent_id``.
        - ``"pilot"``: a dashboard (Pilot) agent. Pass ``agent_id``.
        - ``"application"``: the URLs of a telephony application. Pass ``application_id``.
        - ``"human_call"``: nobody answers; your own app drives the calls. Pass nothing else.

        ``numbers`` is one E.164 number or a list. All numbers in one call get the same target.
        The call is partial-success: read ``ok`` and ``error`` on every item of
        ``result.numbers``. A mistake (unknown ``type``, a missing or surplus ``agent_id`` or
        ``application_id``) raises ``ValueError`` before any request. This form needs the
        platform token (``UNPOD_PLATFORM_TOKEN``) or a JWT; it does not work with a bare API key.
        ``client.telephony.attach`` is the same method under its older name.

        Old form, still working but deprecated: ``attach(number_id, agent_id, number=None)``
        returns a :class:`Number` through the speech route. It is used when ``type`` is not one
        of the four above (the second argument is then the agent id), or when ``number=`` is
        given. An old call whose agent is literally named ``agent``, ``pilot``, ``application``,
        ``human_call`` or ``pipeline`` must pass ``agent_id=`` by keyword.
        """
        target = numbers if numbers is not None else number_id
        new_form = (
            number is None
            and isinstance(type, str)
            and type.strip().lower() in ATTACH_TYPES
        )
        if new_form:
            return await self._platform().attach(
                target,
                type,
                agent_id=agent_id,
                application_id=application_id,
                channels_count=channels_count,
                product_id=product_id,
                bridge_slug=bridge_slug,
                region=region,
            )
        # Old form: attach(number_id, agent_id, number=None).
        legacy_agent = type if type is not None else agent_id
        if legacy_agent is None or not isinstance(target, str) or not target:
            raise ValueError(
                "attach needs numbers and a type: "
                "client.numbers.attach(numbers, type, agent_id=... | application_id=...) "
                f"with type one of {sorted(ATTACH_TYPES)}"
            )
        if any(
            v is not None
            for v in (application_id, channels_count, product_id, bridge_slug, region)
        ):
            raise ValueError(
                "application_id, channels_count, product_id, bridge_slug and region "
                f"need type to be one of {sorted(ATTACH_TYPES)}"
            )
        warnings.warn(
            "client.numbers.attach(number_id, agent_id) is deprecated; use "
            "client.numbers.attach(numbers, type='agent', agent_id=...). It keeps working for now.",
            DeprecationWarning,
            stacklevel=2,
        )
        body: dict[str, str] = {"agent_id": legacy_agent}
        if number is not None:
            body["number"] = number
        resp = unwrap_data(
            await self._http.post(
                f"{_NUMBERS}/{target}/attach",
                json=body,
            )
        )
        return Number(**resp)

    async def detach(
        self,
        numbers: str | Sequence[str] | None = None,
        *,
        number_id: str | None = None,
    ) -> Any:
        """Detach numbers, whatever they were attached to. The one way to detach.

        ``numbers`` is one E.164 number (``"+91..."``) or a list of them. The number is
        released, not deleted, so it can be attached again. Partial-success, like
        :meth:`attach`. Same platform-token requirement as :meth:`attach`.
        ``client.telephony.detach`` is the same method under its older name.

        Old form, still working but deprecated: ``detach(number_id)`` with a plain id (one that
        does not start with ``+``) goes through the speech route and returns a :class:`Number`.
        """
        target = numbers if numbers is not None else number_id
        if isinstance(target, str) and target and not target.startswith("+"):
            warnings.warn(
                "client.numbers.detach(number_id) is deprecated; use "
                "client.numbers.detach(numbers) with E.164 numbers. It keeps working for now.",
                DeprecationWarning,
                stacklevel=2,
            )
            resp = unwrap_data(
                await self._http.delete_with_response(f"{_NUMBERS}/{target}/attach")
            )
            return Number(**resp)
        if target is None:
            raise ValueError("detach needs numbers: one E.164 number or a list of them")
        return await self._platform().detach(target)

    def _platform(self) -> Any:
        if self._telephony is None:
            raise RuntimeError(
                "this NumbersResource is not wired to the platform plane; use client.numbers"
            )
        return self._telephony
