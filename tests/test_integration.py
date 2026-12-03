"""End-to-end tests inside a real (in-memory) Home Assistant.

The language model is replaced by a script of canned replies, so these tests
check everything *around* the model: the chat loop, tools, policy and panel.
"""

import json
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from homeassistant.components import conversation
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import Context
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.warmind.const import DEFAULT_MODULES, DOMAIN
from custom_components.warmind.core import Caller, Source
from custom_components.warmind.core.llama_client import (
    ChatReply,
    LlamaClient,
    LlamaError,
    ToolCall,
)
from custom_components.warmind.runtime import get_runtime

ADMIN_CHAT = Caller(source=Source.CHAT, user_id="admin", is_admin=True)
VOICE = Caller(source=Source.VOICE)
FACE = Caller(source=Source.FACE)


@pytest.fixture
def llama():
    """Stand in for llama-server. Set ``llama.side_effect`` to script replies."""
    with (
        patch.object(LlamaClient, "models", AsyncMock(return_value=["test-model"])),
        patch.object(LlamaClient, "chat", AsyncMock()) as chat,
    ):
        yield chat


@pytest.fixture
async def runtime(hass, enable_custom_integrations, llama):
    assert await async_setup_component(hass, "homeassistant", {})
    hass.states.async_set("light.hall", "off", {"friendly_name": "Hall Light"})
    hass.states.async_set("light.secret", "off", {"friendly_name": "Secret Light"})
    hass.states.async_set("lock.front", "locked", {"friendly_name": "Front Door"})
    hass.states.async_set(
        "cover.garage", "closed", {"friendly_name": "Garage", "device_class": "garage"}
    )
    hass.states.async_set(
        "camera.porch", "idle", {"friendly_name": "Porch", "access_token": "abc123"}
    )
    for entity_id in ("light.hall", "camera.porch"):
        async_expose_entity(hass, "conversation", entity_id, True)
    # The lock and garage are NOT exposed to Assist. They are on Warmind Network's
    # guarded list instead, so only Warmind Network's policy can reach them.
    hass.states.async_set("switch.gate_relay", "off", {"friendly_name": "Gate Relay"})
    hass.states.async_set("cover.side_door", "closed", {"friendly_name": "Side Door"})
    for entity_id in (
        "light.secret", "lock.front", "cover.garage", "switch.gate_relay", "cover.side_door"
    ):
        async_expose_entity(hass, "conversation", entity_id, False)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Warmind Network",
        data={CONF_URL: "http://127.0.0.1:8080", CONF_API_KEY: None, "allow_remote": False},
        options={
            "enabled_modules": DEFAULT_MODULES,
            "guarded_entities": [
                "lock.front", "cover.garage", "switch.gate_relay", "cover.side_door"
            ],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return get_runtime(hass)


def tool_call(name: str, **arguments) -> ChatReply:
    return ChatReply(content="", tool_calls=[ToolCall(id="c1", name=name, arguments=arguments)])


async def converse(hass, text: str) -> str:
    agent_id = "conversation.warmind_network"
    assert hass.states.get(agent_id) is not None
    result = await conversation.async_converse(hass, text, None, Context(), agent_id=agent_id)
    return result.response.speech["plain"]["speech"]


# ---- setup screens -----------------------------------------------------------


async def test_config_flow_finds_the_addon_by_itself(hass, enable_custom_integrations, llama):
    """With the add-on running, setup is: add the integration, press Submit."""
    assert await async_setup_component(hass, "homeassistant", {})
    tried = []

    async def models(self):
        tried.append(self._base)
        if "warmind-llama" not in self._base:
            raise LlamaError("nothing here")
        return ["test-model"]

    with (
        patch(
            "homeassistant.components.hassio.get_addons_info",
            return_value={"core_mosquitto": {}, "a1b2c3d4_warmind_llama": {}},
        ),
        patch.object(LlamaClient, "models", models),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        assert result["type"] == "form" and result["step_id"] == "found"
        assert result["description_placeholders"] == {"url": "http://a1b2c3d4-warmind-llama:8080"}
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["type"] == "create_entry"
        assert result["data"][CONF_URL] == "http://a1b2c3d4-warmind-llama:8080"
        await hass.async_block_till_done()
    assert tried[0] == "http://a1b2c3d4-warmind-llama:8080"


async def test_fresh_install_sets_up_before_any_model_exists(
    hass, enable_custom_integrations, llama
):
    """App installed but not running: setup still completes, and the panel
    (where the model gets chosen) is available."""
    assert await async_setup_component(hass, "homeassistant", {})
    with (
        patch(
            "homeassistant.components.hassio.get_addons_info",
            return_value={"a1b2c3d4_warmind_llama": {}},
        ),
        patch.object(LlamaClient, "models", AsyncMock(side_effect=LlamaError("not running"))),
        # A stopped app's host name cannot be looked up yet. That must not
        # block setup: only a name that resolves to the internet does.
        patch("custom_components.warmind.url_scope", return_value="unknown"),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        assert result["type"] == "form" and result["step_id"] == "app_installed"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["type"] == "create_entry"
        assert result["data"][CONF_URL] == "http://a1b2c3d4-warmind-llama:8080"
        await hass.async_block_till_done()

        runtime = get_runtime(hass)
        assert runtime is not None  # loaded even though the server is down
        status = await runtime.models.status()
        assert status["server"] == {"reachable": False, "loading": False, "models": []}

        # Talking to it gives a clear error, not a crash.
        llama.side_effect = LlamaError("not running")
        result = await conversation.async_converse(
            hass, "hello", None, Context(), agent_id="conversation.warmind_network"
        )
        assert result.response.response_type.value == "error"


@pytest.mark.parametrize(
    ("scope", "allow_remote", "loads"),
    [
        ("local", False, True),
        ("unknown", False, True),
        ("public", False, False),  # the name now leads to the internet: refuse
        ("public", True, True),  # unless you chose to allow that
    ],
)
async def test_offline_guard_is_checked_again_at_every_start(
    hass, enable_custom_integrations, llama, scope, allow_remote, loads
):
    assert await async_setup_component(hass, "homeassistant", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Warmind Network",
        data={CONF_URL: "http://llm.home:8080", CONF_API_KEY: None, "allow_remote": allow_remote},
        options={"enabled_modules": DEFAULT_MODULES},
    )
    entry.add_to_hass(hass)
    with patch("custom_components.warmind.url_scope", return_value=scope):
        assert await hass.config_entries.async_setup(entry.entry_id) is loads
        await hass.async_block_till_done()
    assert (get_runtime(hass) is not None) is loads
    assert llama.await_count == 0  # and nothing was sent anywhere


async def test_config_flow_copes_when_supervisor_is_not_ready(
    hass, enable_custom_integrations, llama
):
    """Newer Home Assistant raises instead of returning nothing here."""
    from homeassistant.exceptions import HomeAssistantError

    assert await async_setup_component(hass, "homeassistant", {})
    with (
        patch(
            "homeassistant.components.hassio.get_addons_info",
            side_effect=HomeAssistantError("not ready"),
        ),
        patch.object(LlamaClient, "models", AsyncMock(side_effect=LlamaError("nothing"))),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] == "form" and result["step_id"] == "manual"


async def test_config_flow_refuses_internet_addresses(hass, enable_custom_integrations, llama):
    assert await async_setup_component(hass, "homeassistant", {})
    with patch(
        "custom_components.warmind.config_flow.WarmindConfigFlow._find_server",
        AsyncMock(return_value=(None, False)),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["step_id"] == "manual"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "http://8.8.8.8:8080", "allow_remote": False}
    )
    assert result["errors"] == {"base": "not_local"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "http://127.0.0.1:8080/", "allow_remote": False}
    )
    assert result["type"] == "create_entry"
    assert result["data"][CONF_URL] == "http://127.0.0.1:8080"
    await hass.async_block_till_done()


# ---- the chat loop -----------------------------------------------------------


async def test_conversation_runs_a_tool_and_answers(hass, runtime, llama):
    turn_on = async_mock_service(hass, "light", "turn_on")
    llama.side_effect = [
        tool_call(
            "home__control",
            entity_ids=["light.hall"],
            action="turn_on",
            data={"brightness_pct": 40},
        ),
        ChatReply(content="The hall light is on."),
    ]
    assert await converse(hass, "turn on the hall light") == "The hall light is on."

    assert len(turn_on) == 1
    assert turn_on[0].data == {"entity_id": ["light.hall"], "brightness_pct": 40}

    first_messages, first_tools = llama.call_args_list[0].args
    system = first_messages[0]["content"]
    assert "light.hall" in system and "light.secret" not in system
    tool_names = {t["function"]["name"] for t in first_tools}
    assert {"home__control", "scheduler__schedule_action", "presence__who_is_home"} <= tool_names
    control = next(t for t in first_tools if t["function"]["name"] == "home__control")
    assert control["function"]["parameters"]["required"] == ["entity_ids", "action"]

    second_messages = llama.call_args_list[1].args[0]
    assert second_messages[-1]["role"] == "tool"
    assert json.loads(second_messages[-1]["content"])["success"] is True


async def test_hidden_and_unknown_entities_are_refused(hass, runtime):
    turn_on = async_mock_service(hass, "light", "turn_on")
    for entity_id in ("light.secret", "light.nope", "not an id", "warmind.approve_action"):
        result = await runtime.registry.call(
            "home__control", {"entity_ids": [entity_id], "action": "turn_on"}, ADMIN_CHAT
        )
        assert result["error"] == "tool_error", entity_id
    result = await runtime.registry.call(
        "home__control", {"entity_ids": ["light.hall"], "action": "reload"}, ADMIN_CHAT
    )
    assert result["error"] == "tool_error"
    assert turn_on == []


async def test_extra_settings_are_allowlisted(hass, runtime):
    turn_on = async_mock_service(hass, "light", "turn_on")
    lock = async_mock_service(hass, "lock", "lock")

    async def control(entity_id, action, data, caller=ADMIN_CHAT):
        return await runtime.registry.call(
            "home__control",
            {"entity_ids": [entity_id], "action": action, "data": data},
            caller,
        )

    for data in (
        {"entity_id": "light.secret"},  # smuggle a different target
        {"area_id": "bedroom"},
        {"brightness_pct": 40, "profile": "x"},  # a setting that is not on the list
        {"color_name": "x" * 500},  # absurdly long
        {"rgb_color": [1, 2, 3, 4, 5]},
        {"brightness_pct": {"nested": "thing"}},
        {"effect": ["{{ states('lock.front') }}"]},
    ):
        result = await control("light.hall", "turn_on", data)
        assert result["error"] == "tool_error", data
    # The model may not supply a lock code, even for the "safe" direction.
    assert (await control("lock.front", "lock", {"code": "1234"}))["error"] == "tool_error"
    assert turn_on == [] and lock == []

    ok = await control("light.hall", "turn_on", {"rgb_color": [255, 120, 0], "transition": 2})
    assert ok["success"] is True
    assert turn_on[0].data == {
        "entity_id": ["light.hall"], "rgb_color": [255, 120, 0], "transition": 2
    }

    # The same check applies when a timer or a face rule is stored.
    scheduled = await runtime.registry.call(
        "scheduler__schedule_action",
        {"entity_ids": ["light.hall"], "action": "turn_on", "delay_seconds": 60,
         "data": {"entity_id": "light.secret"}},
        ADMIN_CHAT,
    )
    assert scheduled["error"] == "tool_error"


async def test_anything_on_the_guarded_list_needs_approval(hass, runtime):
    switch_on = async_mock_service(hass, "switch", "turn_on")
    switch_off = async_mock_service(hass, "switch", "turn_off")
    open_cover = async_mock_service(hass, "cover", "open_cover")
    close_cover = async_mock_service(hass, "cover", "close_cover")

    async def control(entity_id, action, caller):
        return await runtime.registry.call(
            "home__control", {"entity_ids": [entity_id], "action": action}, caller
        )

    # A guarded switch: nobody can say which way is "safe", so both need approval.
    for action in ("turn_on", "turn_off"):
        assert (await control("switch.gate_relay", action, VOICE))["status"] == "needs_confirmation"
        assert (await control("switch.gate_relay", action, FACE))["error"] == "denied"
    # A guarded cover counts as a door even though it does not say it is one.
    assert (await control("cover.side_door", "open_cover", VOICE))["status"] == "needs_confirmation"
    assert (await control("cover.side_door", "open_cover", FACE))["error"] == "denied"
    assert switch_on == [] and switch_off == [] and open_cover == []
    # Closing is still an everyday action.
    assert (await control("cover.side_door", "close_cover", FACE))["success"] is True
    assert len(close_cover) == 1

    # And such a switch cannot be put in a timer or a face rule.
    scheduled = await runtime.registry.call(
        "scheduler__schedule_action",
        {"entity_ids": ["switch.gate_relay"], "action": "turn_on", "delay_seconds": 60},
        ADMIN_CHAT,
    )
    assert scheduled["error"] == "tool_error"


async def test_get_state_hides_tokens(hass, runtime):
    result = await runtime.registry.call("home__get_state", {"entity_id": "camera.porch"}, VOICE)
    assert result["attributes"]["access_token"] == "***"


# ---- security-sensitive actions ----------------------------------------------


async def test_unlock_needs_approval_in_the_panel(hass, runtime, llama, hass_ws_client):
    unlock = async_mock_service(hass, "lock", "unlock")
    llama.side_effect = [
        tool_call("home__control", entity_ids=["lock.front"], action="unlock"),
        ChatReply(content="An administrator needs to approve that."),
    ]
    await converse(hass, "unlock the front door")
    assert unlock == []
    told_model = json.loads(llama.call_args_list[1].args[0][-1]["content"])
    assert told_model["status"] == "needs_confirmation"

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "warmind/overview"})
    overview = (await client.receive_json())["result"]
    assert [p["summary"] for p in overview["pending"]] == ["unlock: Front Door"]
    assert overview["audit"][0]["outcome"] == "needs_confirmation"
    assert told_model["message"].find(overview["pending"][0]["id"]) == -1

    await client.send_json_auto_id(
        {"type": "warmind/approve", "action_id": overview["pending"][0]["id"]}
    )
    assert (await client.receive_json())["result"]["success"] is True
    await hass.async_block_till_done()
    assert len(unlock) == 1 and unlock[0].data == {"entity_id": ["lock.front"]}


async def test_approval_notification_hides_the_id_and_is_cleared(hass, runtime, hass_ws_client):
    from homeassistant.components.persistent_notification import (
        _async_get_or_create_notifications,
    )

    async_mock_service(hass, "lock", "unlock")
    await runtime.registry.call(
        "home__control", {"entity_ids": ["lock.front"], "action": "unlock"}, VOICE
    )
    action_id = runtime.registry.pending()[0]["id"]
    notifications = _async_get_or_create_notifications(hass)
    assert len(notifications) == 1
    (notification_id, notification), = notifications.items()
    assert action_id not in notification_id
    assert action_id not in notification["message"] + notification["title"]

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "warmind/reject", "action_id": action_id})
    assert (await client.receive_json())["result"] == {"rejected": True}
    assert _async_get_or_create_notifications(hass) == {}


async def test_face_reports_cannot_come_from_ordinary_accounts(
    hass, runtime, hass_read_only_user
):
    from homeassistant.exceptions import Unauthorized

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "report_face",
            {"name": "anna", "camera": "porch", "confidence": 0.99},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    sightings = await runtime.registry.call("presence__recent_sightings", {}, VOICE)
    assert sightings == {"sightings": []}


async def test_locking_is_an_everyday_action(hass, runtime):
    lock = async_mock_service(hass, "lock", "lock")
    result = await runtime.registry.call(
        "home__control", {"entity_ids": ["lock.front"], "action": "lock"}, VOICE
    )
    assert result["success"] is True and len(lock) == 1


async def test_panel_api_is_admin_only(hass, runtime, hass_ws_client, hass_read_only_access_token):
    client = await hass_ws_client(hass, hass_read_only_access_token)
    for message in (
        {"type": "warmind/overview"},
        {"type": "warmind/approve", "action_id": "x"},
        {"type": "warmind/reject", "action_id": "x"},
        {"type": "warmind/server/status"},
        {"type": "warmind/server/apply", "rpc_servers": ["192.168.1.21"], "model": ""},
        {"type": "warmind/models/search", "query": "qwen"},
        {"type": "warmind/models/files", "repo": "a/b"},
        {"type": "warmind/models/download", "repo": "a/b", "path": "m.gguf"},
        {"type": "warmind/models/cancel", "name": "m.gguf"},
        {"type": "warmind/models/delete", "name": "m.gguf"},
    ):
        await client.send_json_auto_id(message)
        reply = await client.receive_json()
        assert reply["success"] is False and reply["error"]["code"] == "unauthorized"


# ---- faces -------------------------------------------------------------------


async def _add_rule(runtime, **rule):
    asked = await runtime.registry.call("presence__add_arrival_rule", rule, ADMIN_CHAT)
    assert asked["status"] == "needs_confirmation"  # even an admin's chat must confirm
    return await runtime.registry.approve(runtime.registry.pending()[0]["id"])


async def test_face_rule_turns_on_lights_but_can_never_open_doors(hass, runtime):
    turn_on = async_mock_service(hass, "light", "turn_on")
    open_cover = async_mock_service(hass, "cover", "open_cover")

    refused = await _add_rule(
        runtime,
        person="Anna",
        actions=[{"entity_ids": ["cover.garage"], "action": "open_cover"}],
    )
    assert refused["error"] == "tool_error" and "not a key" in refused["message"]

    created = await _add_rule(
        runtime,
        person="Anna",
        camera="porch",
        actions=[{"entity_ids": ["light.hall"], "action": "turn_on"}],
    )
    assert created["created"] is True

    async def report(name, confidence, camera="porch"):
        await hass.services.async_call(
            DOMAIN,
            "report_face",
            {"name": name, "camera": camera, "confidence": confidence},
            blocking=True,
        )
        await hass.async_block_till_done()

    await report("anna", 0.6)  # not confident enough
    await report("bob", 0.99)  # wrong person
    await report("anna", 0.99, camera="garage")  # wrong camera
    assert turn_on == []
    await report("ANNA", 0.95)
    assert len(turn_on) == 1
    await report("anna", 0.95)  # cooldown
    assert len(turn_on) == 1

    # Even if a rule somehow held a sensitive action, the FACE source is refused.
    result = await runtime.registry.call(
        "home__control", {"entity_ids": ["cover.garage"], "action": "open_cover"}, FACE
    )
    assert result["error"] == "denied" and open_cover == []

    graph = runtime.registry.module("presence").graph()
    assert {n["kind"] for n in graph["nodes"]} == {"person", "rule", "target"}


# ---- scheduler ---------------------------------------------------------------


async def test_scheduler_runs_later_and_refuses_sensitive_actions(hass, runtime):
    turn_off = async_mock_service(hass, "light", "turn_off")
    scheduled = await runtime.registry.call(
        "scheduler__schedule_action",
        {"entity_ids": ["light.hall"], "action": "turn_off", "delay_seconds": "60"},
        VOICE,
    )
    assert scheduled["scheduled"] is True
    listed = await runtime.registry.call("scheduler__list_scheduled", {}, VOICE)
    assert len(listed["jobs"]) == 1
    assert turn_off == []

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert len(turn_off) == 1
    assert (await runtime.registry.call("scheduler__list_scheduled", {}, VOICE))["jobs"] == []

    refused = await runtime.registry.call(
        "scheduler__schedule_action",
        {"entity_ids": ["lock.front"], "action": "unlock", "delay_seconds": 60},
        ADMIN_CHAT,
    )
    assert refused["error"] == "tool_error"
    both = await runtime.registry.call(
        "scheduler__schedule_action",
        {"entity_ids": ["light.hall"], "action": "turn_off", "delay_seconds": 60, "at": "07:00"},
        VOICE,
    )
    assert both["error"] == "tool_error"


async def test_unload(hass, runtime):
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert get_runtime(hass) is None


# ---- options and your own modules --------------------------------------------


async def test_options_flow_and_paranoid_mode(hass, runtime):
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "form"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "enabled_modules": ["home"],
            "guarded_entities": ["lock.front"],
            "auto_allow": "read",
            "allow_downloads": True,
            "rate_limit_per_minute": 10,
            "temperature": 0.2,
            "max_tokens": 512,
        },
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()

    registry = get_runtime(hass).registry  # the entry reloaded with new options
    turn_on = async_mock_service(hass, "light", "turn_on")
    asked = await registry.call(
        "home__control", {"entity_ids": ["light.hall"], "action": "turn_on"}, ADMIN_CHAT
    )
    assert asked["status"] == "needs_confirmation" and turn_on == []
    disabled = await registry.call("scheduler__list_scheduled", {}, ADMIN_CHAT)
    assert disabled["error"] == "denied"
    assert {s.module_id for s in registry.enabled_tools()} == {"home"}


async def test_user_module_is_only_imported_when_enabled(
    hass, enable_custom_integrations, llama, tmp_path
):
    import shutil
    from pathlib import Path

    example = Path(__file__).parent.parent / "examples/warmind_modules/house_notes.py"
    shutil.copy(example, tmp_path / "house_notes.py")
    (tmp_path / "broken.py").write_text("raise RuntimeError('I should never run')")

    assert await async_setup_component(hass, "homeassistant", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Warmind Network",
        data={CONF_URL: "http://127.0.0.1:8080", CONF_API_KEY: None, "allow_remote": False},
        options={"enabled_modules": ["home", "house_notes"]},
    )
    entry.add_to_hass(hass)
    with patch("custom_components.warmind.USER_MODULES_DIR", str(tmp_path)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    registry = get_runtime(hass).registry

    assert registry.module("house_notes") is not None
    assert registry.module("broken") is None  # present on disk, not enabled, never imported
    saved = await registry.call("house_notes__add_note", {"text": "bins on Tuesday"}, VOICE)
    assert saved == {"saved": True, "count": 1}
    listed = await registry.call("house_notes__list_notes", {}, VOICE)
    assert listed == {"notes": ["bins on Tuesday"]}
    cleared = await registry.call("house_notes__clear_notes", {}, VOICE)
    assert cleared["status"] == "needs_confirmation"


async def test_approve_service_is_admin_only(hass, runtime, hass_read_only_user):
    from homeassistant.exceptions import Unauthorized

    unlock = async_mock_service(hass, "lock", "unlock")
    await runtime.registry.call(
        "home__control", {"entity_ids": ["lock.front"], "action": "unlock"}, VOICE
    )
    action_id = runtime.registry.pending()[0]["id"]
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "approve_action",
            {"action_id": action_id},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    assert unlock == []
    await hass.services.async_call(
        DOMAIN, "reject_action", {"action_id": action_id}, blocking=True
    )
    assert runtime.registry.pending() == []


async def test_patterns_reads_the_recorder(recorder_mock, hass, runtime):
    """Smoke test: the history query runs. The habit maths is tested in test_core."""
    result = await runtime.registry.call("patterns__suggest_routines", {"days": 7}, VOICE)
    assert result["days_analysed"] == 7
    assert result["entities_checked"] == 4  # the light, two guarded covers, one guarded switch
    assert result["habits"] == []
