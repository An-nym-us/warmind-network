"""The sidebar panel and the data API behind it.

The panel is one JavaScript file with no build step and no downloads from the
internet. It talks to Home Assistant over three websocket commands, all of
which require an administrator:

    warmind/overview   everything the panel shows, as plain JSON
    warmind/approve    run a pending action
    warmind/reject     discard a pending action
    warmind/server/*   the model server: status, GPU machines, model choice
    warmind/models/*   search Hugging Face, download, cancel, delete

``warmind/overview`` is also the intended entry point for other front ends
(for example a 3D model of the house): it is plain data, not HTML.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.components import (
    frontend,
    panel_custom,
    persistent_notification,
    websocket_api,
)
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant, callback

from .const import CONF_MODEL, DOMAIN
from .core.hub import HubError
from .runtime import Runtime, get_runtime

PANEL_URL = "/warmind_static"
PANEL_FILE = "warmind-panel.js"
_SETUP_DONE = f"{DOMAIN}_panel_ready"


async def async_setup_panel(hass: HomeAssistant) -> None:
    if not hass.data.get(_SETUP_DONE):
        # Static paths and websocket commands can only be registered once.
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    PANEL_URL, str(Path(__file__).parent / "frontend"), cache_headers=False
                )
            ]
        )
        websocket_api.async_register_command(hass, ws_overview)
        websocket_api.async_register_command(hass, ws_approve)
        websocket_api.async_register_command(hass, ws_reject)
        for command in MODEL_COMMANDS:
            websocket_api.async_register_command(hass, command)
        hass.data[_SETUP_DONE] = True

    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=DOMAIN,
        webcomponent_name="warmind-panel",
        sidebar_title="Warmind Network",
        sidebar_icon="mdi:graph-outline",
        module_url=f"{PANEL_URL}/{PANEL_FILE}",
        require_admin=True,
    )


@callback
def async_remove_panel(hass: HomeAssistant) -> None:
    frontend.async_remove_panel(hass, DOMAIN, warn_if_unknown=False)


def approval_notification_id(action_id: str) -> str:
    """Name of the "needs your approval" notification for a pending action.

    Notifications can be seen by every Home Assistant user, so the name is a
    hash: it identifies the notification without revealing the approval id.
    """
    return f"{DOMAIN}_approval_{hashlib.sha256(action_id.encode()).hexdigest()[:12]}"


@callback
def async_dismiss_approval(hass: HomeAssistant, action_id: str) -> None:
    persistent_notification.async_dismiss(hass, approval_notification_id(action_id))


def build_overview(runtime: Runtime) -> dict[str, Any]:
    registry = runtime.registry
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    for module in registry.modules:
        if not registry.is_enabled(module.id):
            continue
        graph = module.graph()
        for node in graph.get("nodes", []):
            nodes.setdefault(node["id"], node)  # two rules can share a target
        edges.extend(graph.get("edges", []))
    return {
        "server": {
            "url": runtime.entry.data[CONF_URL],
            "model": runtime.entry.options.get(CONF_MODEL) or "server default",
        },
        "modules": registry.describe(),
        "graph": {"nodes": list(nodes.values()), "edges": edges},
        "pending": registry.pending(),
        "audit": runtime.audit.recent(40),
    }


def _runtime_or_error(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> Runtime | None:
    runtime = get_runtime(hass)
    if runtime is None:
        connection.send_error(msg["id"], "not_loaded", "Warmind Network is not set up")
    return runtime


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "warmind/overview"})
@callback
def ws_overview(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    if (runtime := _runtime_or_error(hass, connection, msg)) is not None:
        connection.send_result(msg["id"], build_overview(runtime))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): "warmind/approve", vol.Required("action_id"): str}
)
@websocket_api.async_response
async def ws_approve(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    if (runtime := _runtime_or_error(hass, connection, msg)) is not None:
        result = await runtime.registry.approve(msg["action_id"])
        async_dismiss_approval(hass, msg["action_id"])
        connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): "warmind/reject", vol.Required("action_id"): str}
)
@callback
def ws_reject(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    if (runtime := _runtime_or_error(hass, connection, msg)) is not None:
        rejected = runtime.registry.reject(msg["action_id"])
        async_dismiss_approval(hass, msg["action_id"])
        connection.send_result(msg["id"], {"rejected": rejected})


# ---- model server and model downloads ---------------------------------------------


def _model_command(schema: dict, handler):
    """Wrap a ModelManager call as an admin-only websocket command.

    A HubError (a problem the person can fix) becomes a readable error in the
    panel instead of a stack trace.
    """

    @websocket_api.require_admin
    @websocket_api.websocket_command(schema)
    @websocket_api.async_response
    async def command(
        hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
    ) -> None:
        if (runtime := _runtime_or_error(hass, connection, msg)) is None:
            return
        try:
            connection.send_result(msg["id"], await handler(runtime.models, msg))
        except HubError as err:
            connection.send_error(msg["id"], "warmind_error", str(err))

    return command


async def _delete(models, msg):
    await models.delete(msg["name"])
    return {"deleted": True}


async def _cancel(models, msg):
    return {"cancelled": models.cancel(msg["name"])}


_TEXT = vol.All(str, vol.Length(min=1, max=300))

MODEL_COMMANDS = [
    _model_command(
        {vol.Required("type"): "warmind/server/status"}, lambda m, msg: m.status()
    ),
    _model_command(
        {
            vol.Required("type"): "warmind/server/apply",
            vol.Required("rpc_servers"): [vol.All(str, vol.Length(max=100))],
            vol.Required("model"): vol.All(str, vol.Length(max=300)),
        },
        lambda m, msg: m.apply(msg["rpc_servers"], msg["model"]),
    ),
    _model_command({vol.Required("type"): "warmind/server/stop"}, lambda m, msg: m.stop()),
    _model_command(
        {vol.Required("type"): "warmind/server/check_updates"},
        lambda m, msg: m.check_updates(),
    ),
    _model_command(
        {vol.Required("type"): "warmind/server/update"}, lambda m, msg: m.update_app()
    ),
    _model_command(
        {vol.Required("type"): "warmind/models/search", vol.Required("query"): _TEXT},
        lambda m, msg: m.search(msg["query"]),
    ),
    _model_command(
        {vol.Required("type"): "warmind/models/files", vol.Required("repo"): _TEXT},
        lambda m, msg: m.files(msg["repo"]),
    ),
    _model_command(
        {
            vol.Required("type"): "warmind/models/download",
            vol.Required("repo"): _TEXT,
            vol.Required("path"): _TEXT,
        },
        lambda m, msg: m.start_download(msg["repo"], msg["path"]),
    ),
    _model_command(
        {vol.Required("type"): "warmind/models/cancel", vol.Required("name"): _TEXT}, _cancel
    ),
    _model_command(
        {vol.Required("type"): "warmind/models/delete", vol.Required("name"): _TEXT}, _delete
    ),
]
