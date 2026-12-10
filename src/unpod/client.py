"""Sync and async management SDK entry points."""

from __future__ import annotations

import asyncio
import inspect
import os
import threading
from typing import Any

from dotenv import load_dotenv

from unpod._base_url import platform_base, service_base
from unpod.agents import AgentsNamespace
from unpod.management._auth import Auth, BearerAuth, TokenAuth
from unpod.management._http import AsyncHTTPClient
from unpod.management.agent import AgentNamespace
from unpod.management.analytics import AnalyticsResource
from unpod.management.api_keys import ApiKeysResource
from unpod.management.assistants import AssistantsResource
from unpod.management.calls import CallsResource
from unpod.management.domain_dictionaries import DomainDictionariesResource
from unpod.management.flows import FlowsResource
from unpod.management.journeys import JourneysResource
from unpod.management.numbers import NumbersResource
from unpod.management.pipes import PipesResource
from unpod.management.recordings import RecordingsResource
from unpod.management.sessions import SessionsResource
from unpod.management.tools import ToolsResource
from unpod.management.transcripts import TranscriptsResource
from unpod.management.trunks import TrunksResource
from unpod.management.voice_profiles import VoiceProfilesResource
from unpod.telephony import TelephonyNamespace

load_dotenv()


class AsyncClient:
    """Async management SDK entry point."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        orchestrator_base_url: str | None = None,
        auth: Auth | None = None,
    ) -> None:
        """Create an async management client.

        **Auth / mode.** Pass an ``auth`` strategy to choose how requests are
        authenticated:

        - ``BearerAuth(api_key)`` — *direct* mode against supervoice (the
          default when ``api_key`` / ``UNPOD_API_KEY`` is supplied).
        - ``JWTAuth(token, org_handle)`` — *proxy* mode against the unpod
          backend-core proxy. Point ``base_url`` at the proxy
          (``https://<host>/api/v2/platform/speech``); the resource paths are
          identical to direct mode.

        The REST base URL is resolved in order: ``base_url`` arg,
        ``UNPOD_SERVICE_BASE_URL`` env, ``https://<UNPOD_BASE_URL>/platform``
        when ``UNPOD_BASE_URL`` is set, else the hosted default.

        Session lifecycle ops (``end``/``transfer``/``merge``) target a
        separate orchestrator service and are **not available in proxy mode**
        (the proxy fronts the management plane only). Its base URL is resolved
        in order: ``orchestrator_base_url`` arg, ``UNPOD_ORCHESTRATOR_BASE_URL``
        env, else derived by swapping a trailing ``/platform`` in ``base_url``
        for ``/orchestrator``, else ``base_url``.
        """
        if auth is None:
            # Proxy mode via backend-core: a DRF ``Token`` (the api-key) plus an
            # ``Org-Handle`` — matches the curl the backend accepts. Preferred
            # when ``UNPOD_PLATFORM_TOKEN`` is set; falls back to a direct
            # supervoice ``Bearer`` api_key otherwise.
            platform_token = os.environ.get("UNPOD_PLATFORM_TOKEN")
            if platform_token:
                auth = TokenAuth(
                    token=platform_token,
                    org_handle=os.environ.get("UNPOD_ORG_HANDLE"),
                )
            else:
                api_key = api_key or os.environ.get("UNPOD_API_KEY")
                if not api_key:
                    raise ValueError(
                        "provide auth=... (BearerAuth/JWTAuth/TokenAuth), "
                        "UNPOD_PLATFORM_TOKEN (+ UNPOD_ORG_HANDLE), or api_key "
                        "(directly or via UNPOD_API_KEY)"
                    )
                auth = BearerAuth(api_key)
        self._auth = auth
        # Retained for backward compatibility; None in JWT/proxy mode.
        self._api_key = api_key or os.environ.get("UNPOD_API_KEY")
        self._base_url = (
            base_url
            or os.environ.get("UNPOD_SERVICE_BASE_URL")
            or service_base()
            or "https://api.unpod.ai/platform"
        )
        self._http = AsyncHTTPClient(auth=auth, base_url=self._base_url)
        orch_base = (
            orchestrator_base_url
            or os.environ.get("UNPOD_ORCHESTRATOR_BASE_URL")
            or (
                self._base_url[: -len("/platform")] + "/orchestrator"
                if self._base_url.endswith("/platform")
                else self._base_url
            )
        )
        self._orch_http = AsyncHTTPClient(auth=auth, base_url=orch_base)
        # backend-core platform plane (telephony): a different service from the
        # supervoice management plane. Requires JWT/proxy auth (Org-Handle-scoped).
        platform_url = (
            os.environ.get("UNPOD_PLATFORM_BASE_URL")
            or platform_base()
            or (
                self._base_url[: -len("/platform")] + "/api/v2/platform"
                if self._base_url.endswith("/platform")
                else self._base_url
            )
        )
        self._platform_http = AsyncHTTPClient(auth=auth, base_url=platform_url)
        self.telephony = TelephonyNamespace(self._platform_http)
        # Voice profiles read from the backend-core platform plane (Django
        # /api/v2/platform/voice-profiles/), same client as telephony.
        self.voice_profiles = VoiceProfilesResource(self._platform_http)
        # Analytics rides the backend-core proxy like every other
        # developer-facing surface: the SDK never talks to supervoice directly,
        # so the proxy stays the one place org resolution and key injection
        # happen (/api/v2/platform + /speech/v1/analytics).
        self.analytics = AnalyticsResource(self._platform_http)
        self.trunks = TrunksResource(self._http)
        self.numbers = NumbersResource(self._http, telephony=self.telephony)
        self.agents = AgentsNamespace(self._http)
        # The words an agent hears and says. Same plane as agents: an agent's
        # ``domain`` tag and the dictionary it names have to be written through
        # one credential, or a tag can point at a dictionary the caller cannot
        # read back.
        self.domain_dictionaries = DomainDictionariesResource(self._http)
        #: Discover tools, author your own, connect them to agents by id.
        self.tools = ToolsResource(self._http)
        # Deprecated for one release; client.agents.voice is the documented
        # surface. Both write the same rows.
        self.pipes = PipesResource(self._http)
        self.agent = AgentNamespace(self._http)
        self.calls = CallsResource(self._http)
        self.flows = FlowsResource(self._http)
        self.assistants = AssistantsResource(self._http)
        self.journeys = JourneysResource(self._http)
        self.sessions = SessionsResource(self._http, orch_http=self._orch_http)
        self.recordings = RecordingsResource(self._http)
        self.transcripts = TranscriptsResource(self._http)

        self.api_keys = ApiKeysResource(self._http)

    async def __aenter__(self) -> "AsyncClient":
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._http.close()
        await self._orch_http.close()
        await self._platform_http.close()


class Client:
    """Blocking management SDK entry point."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        orchestrator_base_url: str | None = None,
        auth: Auth | None = None,
    ) -> None:
        self._async_client = AsyncClient(
            api_key=api_key,
            base_url=base_url,
            orchestrator_base_url=orchestrator_base_url,
            auth=auth,
        )
        self._api_key = self._async_client._api_key
        self._base_url = self._async_client._base_url
        self.voice_profiles = _SyncResource(self._async_client.voice_profiles)
        self.trunks = _SyncResource(self._async_client.trunks)
        self.numbers = _SyncResource(self._async_client.numbers)
        # Nested resource: _SyncResource only wraps callables, so the
        # sub-resource needs its own blocking facade.
        self.numbers.agent = _SyncResource(self._async_client.numbers.agent)
        self.agents = _SyncAgentsNamespace(self._async_client.agents)
        self.domain_dictionaries = _SyncResource(self._async_client.domain_dictionaries)
        self.tools = _SyncResource(self._async_client.tools)
        self.pipes = _SyncResource(self._async_client.pipes)
        self.agent = _SyncAgentNamespace(self._async_client.agent)
        self.calls = _SyncResource(self._async_client.calls)
        self.flows = _SyncResource(self._async_client.flows)
        self.assistants = _SyncResource(self._async_client.assistants)
        self.journeys = _SyncResource(self._async_client.journeys)
        self.sessions = _SyncResource(self._async_client.sessions)
        self.recordings = _SyncResource(self._async_client.recordings)
        self.transcripts = _SyncResource(self._async_client.transcripts)
        self.api_keys = _SyncResource(self._async_client.api_keys)
        self.analytics = _SyncResource(self._async_client.analytics)
        self.telephony = _SyncTelephonyNamespace(self._async_client.telephony)

    def close(self) -> None:
        _run_blocking(self._async_client.close())

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()


class _SyncResource:
    """Thin blocking facade over an async resource."""

    def __init__(self, async_resource: Any) -> None:
        self._async = async_resource

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._async, name)
        if _is_nested_resource(attr):
            # A resource inside a resource (``flows.channels``): blocking too,
            # and still callable when the async one is.
            return _SyncResource(attr)
        if not callable(attr):
            return attr

        def _call(*args: Any, **kwargs: Any) -> Any:
            result = attr(*args, **kwargs)
            if asyncio.iscoroutine(result):
                return _run_blocking(result)
            return result

        return _call

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        result = self._async(*args, **kwargs)
        if asyncio.iscoroutine(result):
            return _run_blocking(result)
        return result


def _is_nested_resource(attr: Any) -> bool:
    """An attribute that is itself a resource object, not a method or a value."""
    return hasattr(attr, "_http") and not inspect.ismethod(attr)


class _SyncAgentNamespace:
    """Blocking facade for the nested agent namespace."""

    def __init__(self, async_namespace: Any) -> None:
        self.voice = _SyncResource(async_namespace.voice)


# One loop per thread, reused by every blocking call: the pooled httpx
# connections bind to the loop that opened them, so a fresh ``asyncio.run``
# per call left the second call on a closed loop ("Event loop is closed").
_THREAD_LOOP = threading.local()


def _run_blocking(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        loop = getattr(_THREAD_LOOP, "loop", None)
        if loop is None or loop.is_closed():
            loop = _THREAD_LOOP.loop = asyncio.new_event_loop()
        return loop.run_until_complete(coro)
    raise RuntimeError(
        "Client cannot be used from a running event loop; use AsyncClient"
    )


class _SyncAgentsNamespace:
    """Blocking facade over ``client.agents`` (nested resources + group verbs)."""

    def __init__(self, async_ns: Any) -> None:
        self._async = async_ns
        self.voice = _SyncResource(async_ns.voice)
        self.numbers = _SyncResource(async_ns.numbers)
        self.tools = _SyncResource(async_ns.tools)

    def list(self) -> Any:
        return _run_blocking(self._async.list())

    def get(self, agent_id: str) -> Any:
        return _run_blocking(self._async.get(agent_id))

    def create(self, agent_id: str, *, brain: Any, **kwargs: Any) -> Any:
        return _run_blocking(self._async.create(agent_id, brain=brain, **kwargs))

    def update(self, agent_id: str, **kwargs: Any) -> Any:
        return _run_blocking(self._async.update(agent_id, **kwargs))

    def delete(self, agent_id: str) -> None:
        return _run_blocking(self._async.delete(agent_id))


class _SyncTelephonyNamespace:
    """Blocking facade over ``client.telephony`` (nested resources + overview)."""

    def __init__(self, async_ns: Any) -> None:
        self._async = async_ns
        self.numbers = _SyncResource(async_ns.numbers)
        self.applications = _SyncResource(async_ns.applications)
        self.trunks = _SyncResource(async_ns.trunks)
        self.calls = _SyncResource(async_ns.calls)
        self.rooms = _SyncResource(async_ns.rooms)
        self.records = _SyncResource(async_ns.records)
        self.inbound = _SyncResource(async_ns.inbound)
        self.ivr_flows = _SyncResource(async_ns.ivr_flows)
        self.webhook_secret = _SyncResource(async_ns.webhook_secret)

    def attach(self, *args: Any, **kwargs: Any) -> Any:
        return _run_blocking(self._async.attach(*args, **kwargs))

    def detach(self, *args: Any, **kwargs: Any) -> Any:
        return _run_blocking(self._async.detach(*args, **kwargs))

    def overview(self) -> Any:
        return _run_blocking(self._async.overview())
