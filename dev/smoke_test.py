"""Smoke test: boot a real Home Assistant (no test harness), load Warmind Network through
its setup flow, and run one conversation with a scripted model."""
import asyncio, inspect, json, logging, pathlib, shutil, sys, tempfile
from unittest.mock import AsyncMock, patch

import homeassistant  # must be first: installs the voluptuous/httpx aliases
from homeassistant import bootstrap, runner
from homeassistant.const import __version__

REPO = pathlib.Path(sys.argv[1])


async def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="warmind_smoke_"))
    shutil.copytree(REPO / "custom_components", tmp / "custom_components")
    (tmp / "configuration.yaml").write_text("homeassistant:\n  name: Smoke\n")
    params = inspect.signature(runner.RuntimeConfig).parameters
    kwargs = {"config_dir": str(tmp), "skip_pip": True}
    kwargs = {k: v for k, v in kwargs.items() if k in params}
    hass = await bootstrap.async_setup_hass(runner.RuntimeConfig(**kwargs))
    assert hass is not None, "Home Assistant did not start"
    await hass.async_block_till_done()
    print("HA", __version__, "started; components:", len(hass.config.components))

    from homeassistant.components import conversation
    from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
    from homeassistant.core import Context
    from custom_components.warmind.core.llama_client import ChatReply, LlamaClient, ToolCall

    hass.states.async_set("light.hall", "off", {"friendly_name": "Hall Light"})
    hass.states.async_set("lock.front", "locked", {"friendly_name": "Front Door"})
    async_expose_entity(hass, "conversation", "light.hall", True)
    async_expose_entity(hass, "conversation", "lock.front", False)
    calls = []
    async def record(call): calls.append((call.domain, call.service, dict(call.data)))
    for domain, service in (("light", "turn_on"), ("lock", "unlock")):
        hass.services.async_register(domain, service, record)

    script = [
        ChatReply("", [ToolCall("c1", "home__control", {"entity_ids": ["light.hall"], "action": "turn_on"})]),
        ChatReply("The hall light is on."),
        ChatReply("", [ToolCall("c2", "home__control", {"entity_ids": ["lock.front"], "action": "unlock"})]),
        ChatReply("That needs approval."),
    ]
    chat = AsyncMock(side_effect=script)
    with patch.object(LlamaClient, "models", AsyncMock(return_value=["m"])), patch.object(LlamaClient, "chat", chat):
        flow = await hass.config_entries.flow.async_init("warmind", context={"source": "user"})
        print("setup flow step:", flow.get("step_id"), "| url:", (flow.get("description_placeholders") or {}).get("url"))
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
        assert result["type"] == "create_entry", result
        await hass.async_block_till_done()
        entry = hass.config_entries.async_entries("warmind")[0]
        print("entry state:", entry.state)
        hass.config_entries.async_update_entry(entry, options={**entry.options, "guarded_entities": ["lock.front"]})
        await hass.async_block_till_done()
        agent = "conversation.warmind_network"
        assert hass.states.get(agent) is not None, hass.states.async_entity_ids("conversation")

        r = await conversation.async_converse(hass, "turn on the hall light", None, Context(), agent_id=agent)
        print("reply 1:", r.response.speech["plain"]["speech"])
        r = await conversation.async_converse(hass, "unlock the front door", None, Context(), agent_id=agent)
        print("reply 2:", r.response.speech["plain"]["speech"])
        await hass.async_block_till_done()

        tools = chat.call_args_list[0].args[1]
        control = next(t for t in tools if t["function"]["name"] == "home__control")
        print("tools sent to model:", len(tools), "| home__control params:", json.dumps(control["function"]["parameters"])[:160])
        told = json.loads(chat.call_args_list[3].args[0][-1]["content"])
        from custom_components.warmind.runtime import get_runtime
        from custom_components.warmind.panel import build_overview
        overview = build_overview(get_runtime(hass))
        print("service calls:", calls)
        print("model was told:", told.get("status"), "| pending in panel:", [p["summary"] for p in overview["pending"]])
        ok = calls == [("light", "turn_on", {"entity_id": ["light.hall"]})] and told.get("status") == "needs_confirmation" and len(overview["pending"]) == 1
        assert "warmind" in hass.data.get("frontend_panels", {}), "panel not registered"
        print("panel registered: True")
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_stop(force=True)
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


logging.basicConfig(level=logging.ERROR)
sys.exit(asyncio.run(main()))
