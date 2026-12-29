"""AgentRunner(service_key=...): the Bearer-key login for internal pools.

A service key is the alternative to ``platform_token`` + ``org_handle``. It is
sent as ``Authorization: Bearer <key>`` with no ``Org-Handle``, and when it is
given the platform-token environment variables are ignored.
"""

from __future__ import annotations

import pytest

from unpod.connectivity.runner import AgentRunner


async def _noop(_ctx) -> None:
    return None


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ("UNPOD_PLATFORM_TOKEN", "UNPOD_ORG_HANDLE", "UNPOD_API_KEY"):
        monkeypatch.delenv(var, raising=False)


def test_service_key_sends_a_bearer_key_and_no_org_handle() -> None:
    runner = AgentRunner(entrypoint=_noop, agent_id="bot", service_key="sk-1")

    assert runner._auth_headers() == {"Authorization": "Bearer sk-1"}


def test_service_key_ignores_the_platform_token_environment(monkeypatch) -> None:
    monkeypatch.setenv("UNPOD_PLATFORM_TOKEN", "env-tok")
    monkeypatch.setenv("UNPOD_ORG_HANDLE", "recalll.co")

    runner = AgentRunner(entrypoint=_noop, agent_id="bot", service_key="sk-1")

    assert runner._auth_headers() == {"Authorization": "Bearer sk-1"}
    assert runner._platform_token is None
    assert runner._org_handle is None


def test_service_key_needs_no_org_handle() -> None:
    # No env, no org_handle: still constructs.
    AgentRunner(entrypoint=_noop, agent_id="bot", service_key="sk-1")


def test_service_key_ignores_an_explicit_org_handle() -> None:
    runner = AgentRunner(
        entrypoint=_noop, agent_id="bot", service_key="sk-1", org_handle="acme"
    )

    assert runner._auth_headers() == {"Authorization": "Bearer sk-1"}


def test_service_key_and_platform_token_together_is_an_error() -> None:
    with pytest.raises(ValueError, match="not both"):
        AgentRunner(
            entrypoint=_noop,
            agent_id="bot",
            service_key="sk-1",
            platform_token="tok",
            org_handle="acme",
        )


def test_no_credential_names_both_login_forms() -> None:
    with pytest.raises(ValueError) as exc:
        AgentRunner(entrypoint=_noop, agent_id="bot")

    msg = str(exc.value)
    assert "UNPOD_PLATFORM_TOKEN" in msg
    assert "service_key" in msg


def test_platform_token_without_org_handle_names_service_key_too() -> None:
    with pytest.raises(ValueError) as exc:
        AgentRunner(entrypoint=_noop, agent_id="bot", platform_token="tok")

    msg = str(exc.value)
    assert "UNPOD_ORG_HANDLE" in msg
    assert "service_key" in msg


@pytest.mark.anyio
async def test_fatal_close_log_names_both_login_forms(monkeypatch, caplog) -> None:
    """A 4001 close stops the runner and the log names both credentials."""
    import logging

    import websockets

    from unpod.connectivity import runner as runner_mod

    class _Refused(Exception):
        code = 4001

    class _Connect:
        def __init__(self, *_a, **_kw) -> None:
            pass

        async def __aenter__(self):
            raise _Refused("refused")

        async def __aexit__(self, *_a) -> None:
            return None

    monkeypatch.setattr(websockets, "connect", _Connect)
    monkeypatch.setattr(runner_mod, "close_code_of", lambda e: getattr(e, "code"))
    runner = AgentRunner(entrypoint=_noop, agent_id="bot", service_key="sk-1")

    with caplog.at_level(logging.ERROR):
        with pytest.raises(runner_mod.RunnerAuthError):
            await runner.run()

    text = caplog.text
    assert "service_key" in text
    assert "UNPOD_PLATFORM_TOKEN" in text
