"""Exercise the real conversation loop with isolated storage, no model or agent processes."""

import asyncio
import json
from pathlib import Path

import pytest
import test_control as shared

from jui import control, control_routing as routing
from jui.control_api import MessageInput
from jui.control_local_models import MUSE_ID, QWEN_ID

store = shared.store
center = shared.center


@pytest.fixture
def calls(center, monkeypatch):
    center.store.seed_muse()
    monkeypatch.setattr(routing, "_installed", lambda _: True)
    seen = []

    async def text(profile, messages, on_delta=None, response_format=None):
        seen.append((profile["id"], messages, response_format))
        if response_format:
            return '{"agents":[]}'
        return "reply"

    monkeypatch.setattr(center.engine, "text", text)
    return seen


def turn(center, prompt, conversation=None, **options):
    async def run():
        task = center.submit(
            conversation or center.store.conversation()["id"], prompt,
            mode="smart", use_memory=False, **options,
        )
        await center.workers[task["id"]]
        return center.store.get("run", task["id"])

    result = asyncio.run(run())
    assert result["status"] == "completed", result.get("error")
    return result


@pytest.mark.parametrize("prompt,model", [
    ("你好，Jui！", "bonsai"), ("What is 4 * 12?", "bonsai"),
    ("Translate this: today is a good day", "bonsai"),
    ("帮我写一个 Python 排序函数", QWEN_ID), ("Write a Python function for sorting.", QWEN_ID),
    ("深入分析为什么会发生死锁", MUSE_ID), ("Prove that sqrt(2) is irrational", MUSE_ID),
])
def test_single_local_reply(center, calls, prompt, model):
    result = turn(center, prompt, use_search=True)
    assert [call[0] for call in calls] == [model]
    assert result["search"] is None and "decision" not in result["profiles"]
    assert result["reply_model"] == center.store.get("model", model)["name"]
    assert center.store.messages(result["conversation_id"])[-1]["reply_model"] == result["reply_model"]
    assert not center.runtime.instances


def test_role_and_manual_overrides(center, calls):
    workspace = center.store.library.active_workspace()["id"]
    center.store.put("workspace_roles", {"id": workspace, "bindings": {"code": MUSE_ID}})
    first = turn(center, "Write a Python function")
    second = turn(center, "ignored", first["conversation_id"],
                  regenerate_run_id=first["id"], model_ref="bonsai")
    assert second["prompt"] == first["prompt"]
    assert [c[0] for c in calls] == [MUSE_ID, "bonsai"]
    assert center.store.resolve("main")["id"] == "bonsai"


@pytest.mark.parametrize("reason", ["missing", "disabled", "changed", "cloud", "long"])
def test_do_not_launch_unsuitable_specialist(center, calls, monkeypatch, reason):
    prompt = "Write a Python function."
    if reason == "missing":
        monkeypatch.setattr(routing, "_installed", lambda _: False)
    if reason == "long":
        prompt += "x" * 3900
    if reason in {"disabled", "changed", "cloud"}:
        provider = center.store.get("provider", QWEN_ID)
        provider.update({"disabled": {"enabled": False}, "changed": {"base_url": "http://localhost:9999"},
                         "cloud": {"local": False}}[reason])
        center.store.put("provider", provider)
    turn(center, prompt)
    assert [c[0] for c in calls] == ["bonsai"]


def test_image_not_persisted_and_history_preserved(center, calls):
    image = "data:image/png;base64,TEST"
    first = turn(center, "这张图里有什么？", image=image)
    assert [c[0] for c in calls] == [MUSE_ID]
    assert calls[0][1][-1]["content"][1]["image_url"]["url"] == image
    assert image not in json.dumps(first)
    assert image not in json.dumps(center.store.messages(first["conversation_id"]))
    prior = turn(center, "Explain " + "a" * 3600)
    calls.clear()
    turn(center, "描述图片", prior["conversation_id"], image=image)
    assert [c[0] for c in calls] == [MUSE_ID, "bonsai"]
    assert prior["prompt"] in [m["content"] for m in calls[-1][1]]
    assert image not in json.dumps(calls[-1][1])


@pytest.mark.parametrize("agent", ["openclaw", "opencode", "hermes"])
def test_named_agent_once_no_implicit_permission(center, calls, monkeypatch, agent):
    starts = []
    target = Path(center.store.library.active_workspace()["path"]) / "demo.txt"
    target.write_text("before")

    async def ensure(name, profile):
        starts.append(name)

    async def delegate(name, *args, **kwargs):
        with pytest.raises(ValueError, match="Web search is disabled"):
            await center.broker.call(name, "search_news", {})
        worker = asyncio.create_task(center.broker.call(
            name, "write_file", {"path": "demo.txt", "content": "after"},
        ))
        approval = await shared.pending(center)
        center.broker.decide(approval, False)
        with pytest.raises(ValueError, match="not approved"):
            await worker
        return "write denied"

    monkeypatch.setattr(center.runtime, "ensure", ensure)
    monkeypatch.setattr(center.adapters, "run", delegate)
    result = turn(center, "@" + agent.upper() + "：修改 demo.txt")
    assert starts == [agent] and target.read_text() == "before"
    assert result["results"] == [{"agent": agent, "output": "write denied"}]
    assert len(calls) == 1 and "write denied" in calls[0][1][-1]["content"]


def test_sakana_requires_separate_confirmation(center, calls):
    with pytest.raises(ValueError, match="Sakana Code"):
        turn(center, "@Sakana Code: write tests")
    assert calls == [] and not center.store.list("run")


@pytest.mark.parametrize("prompt,enabled,expect", [
    ("搜索最新新闻", True, True), ("Search for today's news", True, True),
    ("搜索最新新闻", False, False), ("不要联网，解释最新新闻", True, False),
    ("Do not search the web for today's news", True, False),
    ("搜索本地文件", True, False), ("Look up the latest commits in this repo", True, False),
])
def test_search_and_planner(center, calls, monkeypatch, prompt, enabled, expect):
    seen = []

    async def search(store, query, preferences):
        seen.append(query)
        return [{"title": "Example", "url": "https://example.org/"}]

    monkeypatch.setattr(control, "search", search)
    result = turn(center, prompt, use_search=enabled)
    assert seen == ([prompt] if expect else [])
    assert result["intent"] == "plan"
    assert len(calls) == 2 and calls[0][2]["json_schema"]["strict"]


def test_preflight_before_loading(center, monkeypatch):
    def forbidden(profile):
        pytest.fail("Attempted to start a model")
    monkeypatch.setattr(center.engine, "model_session", forbidden)
    with pytest.raises(ValueError, match="exceeds"):
        asyncio.run(center.engine.text(center.store.resolve("main", override=QWEN_ID),
                                       [{"role": "user", "content": "x" * 5000}]))


def test_opt_in():
    assert MessageInput(prompt="hello").mode == "auto"
    assert MessageInput(prompt="hello", mode="smart").mode == "smart"
