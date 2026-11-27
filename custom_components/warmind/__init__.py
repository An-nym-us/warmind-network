"""Warmind Network: a local, policy-gated LLM agent for Home Assistant.

Read this file first. It wires the pieces together:

    llama-server  <--HTTP-->  LlamaClient
                                   |
    Assist / voice  -->  conversation.py  (the chat loop)
                                   |
                              llm_api.py   (shows tools to the model)
                                   |
                           core/registry.py  --> core/policy.py (may it run?)
                                   |             core/audit.py  (write it down)
                              modules/*.py  (the tools themselves)

    model_manager.py  the panel's "Model server" section: find a model on
                      Hugging Face, download it, point the llama-server app at it
"""

from __future__ import annotations

import importlib.util
import json
import logging
from pathlib import Path

import voluptuous as vol

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_URL, Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import config_validation as cv, llm
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .const import (
    AUDIT_FILE,
    AUDIT_MAX_BYTES,
    CONF_ALLOW_REMOTE,
    CONF_AUTO_ALLOW,
    CONF_ENABLED_MODULES,
    CONF_MODEL,
    CONF_RATE_LIMIT,
    DEFAULT_AUTO_ALLOW,
    DEFAULT_MODULES,
    DEFAULT_RATE_LIMIT,
    DOMAIN,
    EVENT_CONFIRMATION,
    EVENT_TOOL_CALL,
    SERVICE_APPROVE,
    SERVICE_REJECT,
    SERVICE_REPORT_FACE,
    USER_MODULES_DIR,
)
from .core import (
    AuditLog,
    Module,
    PendingAction,
    PolicyEngine,
    PolicySettings,
    Registry,
    Risk,
)
from .core.llama_client import LlamaAuthError, LlamaClient, LlamaError
from .core.netguard import PUBLIC, url_scope
from .llm_api import WarmindAPI
from .model_manager import ModelManager
from .modules import BUILTIN_MODULES
from .panel import (
    approval_notification_id,
    async_dismiss_approval,
    async_remove_panel,
    async_setup_panel,
)
from .runtime import Runtime, get_runtime

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.CONVERSATION]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register services once, when Home Assistant starts."""

    def runtime_or_error() -> Runtime:
        runtime = get_runtime(hass)
        if runtime is None:
            raise ServiceValidationError("Warmind Network is not set up")
        return runtime

    async def require_admin(call: ServiceCall) -> None:
        """Calls made by a person must come from an admin. Calls with no user
        come from automations, which only admins can write."""
        if call.context.user_id is None:
            return
        user = await hass.auth.async_get_user(call.context.user_id)
        if user is None or not user.is_admin:
            raise Unauthorized(context=call.context)

    async def report_face(call: ServiceCall) -> None:
        # Sightings should come from an automation fed by your camera system,
        # not from any household account that can call a service.
        await require_admin(call)
        presence = runtime_or_error().registry.module("presence")
        if presence is not None:
            await presence.async_report_face(
                call.data["name"], call.data.get("camera", ""), call.data["confidence"]
            )

    async def approve(call: ServiceCall) -> None:
        await require_admin(call)
        await runtime_or_error().registry.approve(call.data["action_id"])
        async_dismiss_approval(hass, call.data["action_id"])

    async def reject(call: ServiceCall) -> None:
        await require_admin(call)
        runtime_or_error().registry.reject(call.data["action_id"])
        async_dismiss_approval(hass, call.data["action_id"])

    hass.services.async_register(
        DOMAIN,
        SERVICE_REPORT_FACE,
        report_face,
        schema=vol.Schema(
            {
                vol.Required("name"): vol.All(cv.string, vol.Length(min=1, max=64)),
                vol.Optional("camera", default=""): vol.All(cv.string, vol.Length(max=64)),
                vol.Required("confidence"): vol.All(
                    vol.Coerce(float), vol.Range(min=0, max=1)
                ),
            }
        ),
    )
    action_schema = vol.Schema({vol.Required("action_id"): cv.string})
    hass.services.async_register(DOMAIN, SERVICE_APPROVE, approve, schema=action_schema)
    hass.services.async_register(DOMAIN, SERVICE_REJECT, reject, schema=action_schema)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # The offline guard, again. The address was checked when you set this up,
    # but a host name can be pointed somewhere else later. If it now leads
    # outside your network, refuse to send your home's data there.
    if not entry.data.get(CONF_ALLOW_REMOTE):
        scope = await hass.async_add_executor_job(url_scope, entry.data[CONF_URL])
        if scope == PUBLIC:
            raise ConfigEntryError(
                f"{entry.data[CONF_URL]} now points outside your local network. "
                "Warmind Network will not connect to it."
            )

    client = LlamaClient(
        async_get_clientsession(hass),
        entry.data[CONF_URL],
        entry.data.get(CONF_API_KEY),
        entry.options.get(CONF_MODEL) or None,
    )
    try:
        await client.models()
    except LlamaAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except LlamaError as err:
        # Not fatal. On a fresh install no model has been chosen yet, and the
        # panel (where you choose one) only exists once we are loaded. Until
        # the server answers, the assistant replies that the model is unavailable.
        _LOGGER.warning("llama-server is not answering yet: %s", err)

    audit = AuditLog(sink=_make_audit_sink(hass))
    enabled = set(entry.options.get(CONF_ENABLED_MODULES, DEFAULT_MODULES))
    policy = PolicyEngine(
        PolicySettings(
            enabled_modules=enabled,
            auto_allow_max=(
                Risk.READ
                if entry.options.get(CONF_AUTO_ALLOW, DEFAULT_AUTO_ALLOW) == "read"
                else Risk.CONTROL
            ),
            rate_limit_per_minute=int(
                entry.options.get(CONF_RATE_LIMIT, DEFAULT_RATE_LIMIT)
            ),
        )
    )
    registry = Registry(policy, audit, on_pending=_make_pending_notifier(hass))
    runtime = Runtime(hass, entry, client, registry, audit, ModelManager(hass, entry, client))

    # Built-in modules are always loaded (a disabled one simply has no tools
    # the model can use). Your own modules are only *imported* if enabled,
    # because importing a Python file runs it.
    modules: list[Module] = [cls() for cls in BUILTIN_MODULES]
    for name in await hass.async_add_executor_job(discover_user_modules, hass):
        if name not in enabled:
            continue
        try:
            module_cls = await hass.async_add_executor_job(_import_user_module, hass, name)
            modules.append(module_cls())
        except Exception:  # noqa: BLE001 - a broken user module must not stop setup
            _LOGGER.exception("Could not load user module %s", name)
    for module in modules:
        try:
            await module.async_setup(hass, runtime)
            registry.add_module(module)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not set up module %s", module.id)

    hass.data[DOMAIN] = runtime
    entry.async_on_unload(llm.async_register_api(hass, WarmindAPI(hass, runtime)))
    await async_setup_panel(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    runtime: Runtime | None = hass.data.pop(DOMAIN, None)
    if runtime is not None:
        for module in runtime.registry.modules:
            await module.async_unload()
        await runtime.models.async_unload()
    async_remove_panel(hass)
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Options changed: reload so the new policy takes effect."""
    await hass.config_entries.async_reload(entry.entry_id)


# ---- your own modules --------------------------------------------------------


def discover_user_modules(hass: HomeAssistant) -> list[str]:
    """Names of the .py files in <config>/warmind_modules. Does not import them."""
    folder = Path(hass.config.path(USER_MODULES_DIR))
    if not folder.is_dir():
        return []
    return sorted(
        p.stem for p in folder.glob("*.py") if p.stem.isidentifier() and p.stem[0] != "_"
    )


def _import_user_module(hass: HomeAssistant, name: str) -> type[Module]:
    path = Path(hass.config.path(USER_MODULES_DIR)) / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"warmind_user_{name}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {path}")
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    for value in vars(loaded).values():
        if isinstance(value, type) and issubclass(value, Module) and value is not Module:
            if value.id != name:
                raise ValueError(f"{path.name}: the module id must be '{name}'")
            return value
    raise ImportError(f"{path.name} does not define a Module subclass")


# ---- audit log and confirmations ---------------------------------------------


def _make_audit_sink(hass: HomeAssistant):
    path = Path(hass.config.path(AUDIT_FILE))

    def append(line: str) -> None:
        if path.exists() and path.stat().st_size > AUDIT_MAX_BYTES:
            path.replace(path.with_suffix(".jsonl.1"))
        with path.open("a", encoding="utf-8") as file:
            file.write(line + "\n")

    @callback
    def sink(entry: dict) -> None:
        hass.bus.async_fire(EVENT_TOOL_CALL, entry)
        hass.async_add_executor_job(append, json.dumps(entry, default=str))

    return sink


def _make_pending_notifier(hass: HomeAssistant):
    @callback
    def notify(pending: PendingAction) -> None:
        hass.bus.async_fire(
            EVENT_CONFIRMATION,
            {
                "action_id": pending.id,
                "summary": pending.summary,
                "risk": pending.risk.name.lower(),
                "source": str(pending.caller.source),
            },
        )
        persistent_notification.async_create(
            hass,
            f"**{pending.summary}** was requested via {pending.caller.source}. "
            "Open the Warmind Network panel to approve or reject it. "
            "The request expires after two minutes.",
            title="Warmind Network needs your approval",
            notification_id=approval_notification_id(pending.id),
        )

    return notify
