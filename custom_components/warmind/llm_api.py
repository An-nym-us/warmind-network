"""Shows Warmind Network's tools to language models through Home Assistant's LLM API.

Home Assistant has a standard way for integrations to offer tools to *any*
conversation agent. Registering here means the tools work with Warmind Network's
own agent and with other agents (for example the built-in Ollama one) if you
pick "Warmind Network tools" in their settings.

Each tool is a thin wrapper: all it does is work out who is calling and hand
the call to the registry, where the policy is enforced.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm

from .const import DOMAIN, LLM_API_ID
from .core import Caller, Risk, Source, ToolSpec

if TYPE_CHECKING:
    from .runtime import Runtime

API_PROMPT = (
    "Tools are named module__tool. Only entities exposed to Assist can be "
    "seen or controlled. Unlocking, disarming and opening entry doors need a "
    "person's approval in the Warmind Network panel; you cannot approve them."
)


async def caller_from_context(hass: HomeAssistant, llm_context: llm.LLMContext) -> Caller:
    """A logged-in user counts as CHAT. No user (a voice satellite) is VOICE."""
    user_id = llm_context.context.user_id if llm_context.context else None
    is_admin = False
    if user_id:
        user = await hass.auth.async_get_user(user_id)
        is_admin = bool(user and user.is_admin)
    return Caller(
        source=Source.CHAT if user_id else Source.VOICE,
        user_id=user_id,
        is_admin=is_admin,
        label=llm_context.device_id or "",
    )


class WarmindTool(llm.Tool):
    def __init__(self, runtime: Runtime, spec: ToolSpec) -> None:
        self._runtime = runtime
        self.name = spec.full_name
        self.description = spec.description
        self.parameters = spec.schema
        self.integration = DOMAIN
        if hasattr(llm, "ToolAnnotations"):  # Home Assistant 2026.10 and later
            self.annotations = llm.ToolAnnotations(
                read_only=spec.risk == Risk.READ,
                destructive=spec.risk >= Risk.SENSITIVE,
            )

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> Any:
        caller = await caller_from_context(hass, llm_context)
        data = await self._runtime.registry.call(
            self.name, tool_input.tool_args, caller
        )
        if hasattr(llm, "ToolResult"):  # Home Assistant 2026.10 and later
            return llm.ToolResult(data, error="error" in data)
        return data


class WarmindAPI(llm.API):
    def __init__(self, hass: HomeAssistant, runtime: Runtime) -> None:
        super().__init__(hass=hass, id=LLM_API_ID, name="Warmind Network tools")
        self._runtime = runtime

    async def async_get_api_instance(self, llm_context: llm.LLMContext) -> llm.APIInstance:
        registry = self._runtime.registry
        prompt = [API_PROMPT]
        for module in registry.modules:
            if registry.is_enabled(module.id) and (extra := module.prompt()):
                prompt.append(extra)
        return llm.APIInstance(
            api=self,
            api_prompt="\n\n".join(prompt),
            llm_context=llm_context,
            tools=[WarmindTool(self._runtime, s) for s in registry.enabled_tools()],
        )
