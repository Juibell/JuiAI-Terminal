import asyncio
from types import SimpleNamespace

import httpx

import update_tools
from jui import control_api
from jui.adapters import Adapters


def test_agent_health_is_concurrent_and_skips_model(monkeypatch):
    async def scenario():
        arrived = set()
        release = asyncio.Event()
        agents = ("openclaw", "hermes", "opencode")
        settings = {"services": {name: f"http://{name}.test" for name in agents}}

        async def respond(request):
            name = request.url.host.split(".")[0]
            arrived.add(name)
            if arrived == set(agents):
                release.set()
            await asyncio.wait_for(release.wait(), 1)
            if name == "hermes":
                raise httpx.ReadTimeout("fixture")
            if name == "opencode":
                raise httpx.ConnectError("fixture")
            return httpx.Response(200, json={})

        make_client = httpx.AsyncClient
        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda **kw: make_client(transport=httpx.MockTransport(respond), **kw),
        )
        adapter = Adapters.__new__(Adapters)
        adapter.settings = settings
        adapter.secrets = dict.fromkeys(agents, "fixture")
        health = await adapter.health(include_model=False)
        assert release.is_set() and health == {
            "openclaw": {"ready": True},
            "hermes": {"ready": False, "timed_out": True},
            "opencode": {"ready": False},
        }

    asyncio.run(scenario())


def test_overlapping_reads_share_probes_and_next_refresh_is_fresh(monkeypatch):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        calls = 0

        async def health(*, include_model):
            nonlocal calls
            assert not include_model
            calls += 1
            entered.set()
            await release.wait()
            return {name: {"ready": False} for name in control_api.AGENTS}

        c = SimpleNamespace(
            adapters=SimpleNamespace(health=health),
            runtime=SimpleNamespace(instances={}),
            store=SimpleNamespace(
                list=lambda _: [], roles_for=lambda _: {"agents": {"opencode": "project-code"}},
                library=SimpleNamespace(preferences=lambda: {"workspace_id": "project"}),
            ),
        )
        monkeypatch.setattr(control_api, "control", lambda _: c)
        monkeypatch.setattr(
            control_api,
            "load_settings",
            lambda: {"executables": dict.fromkeys(control_api.AGENTS, "test")},
        )
        monkeypatch.setattr(
            update_tools, "installed_versions", lambda _, *, git_timeout: {}
        )
        first = asyncio.create_task(control_api.services(None))
        await asyncio.wait_for(entered.wait(), 1)
        second = asyncio.create_task(control_api.services(None))
        await asyncio.sleep(0)
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        release.set()
        results = await second
        assert {row["id"] for row in results} == set(control_api.AGENTS)
        assert next(row["model_ref"] for row in results if row["id"] == "opencode") == "project-code"
        assert calls == 1
        await control_api.services(None)
        assert calls == 2

    asyncio.run(scenario())
