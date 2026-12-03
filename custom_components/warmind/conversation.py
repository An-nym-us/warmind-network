"""The conversation agent: what Assist and voice pipelines talk to.

The loop is short:

1. Ask Home Assistant for the system prompt and the tool list.
2. Send the conversation so far to llama-server.
3. If the model asked for tools, Home Assistant runs them (through the
   registry and its policy) and we go back to step 2 with the results.
4. When the model answers in words, return that.
"""

from __future__ import annotations

import json
from typing import Any

try:  # Home Assistant 2026.10 and later: schemas are "probatio" schemas
    import probatio
except ImportError:  # older Home Assistant: schemas are "voluptuous" schemas
    probatio = None
    from voluptuous_openapi import convert

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, llm
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CONF_MAX_TOKENS,
    CONF_PROMPT,
    CONF_TEMPERATURE,
    DEFAULT_MAX_TOKENS,
    DEFAULT_PROMPT,
    DEFAULT_TEMPERATURE,
    DOMAIN,
    LLM_API_ID,
    MAX_TOOL_ROUNDS,
)
from .core.llama_client import LlamaError, LlamaLoadingError
from .runtime import Runtime, get_runtime


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    runtime = get_runtime(hass)
    if runtime is None:
        raise HomeAssistantError("Warmind Network is not set up")
    async_add_entities([WarmindAgent(entry, runtime)])


def _schema_to_json(schema: Any, custom_serializer: Any) -> dict:
    """Turn a tool's parameter schema into the JSON schema the model is shown."""
    if probatio is not None:
        return probatio.to_openapi(
            schema, custom_serializer=custom_serializer, openapi_version="3.1.0"
        )
    return convert(schema, custom_serializer=custom_serializer)


def _tool_to_openai(tool: llm.Tool, custom_serializer: Any) -> dict:
    """Describe a Home Assistant tool the way llama-server expects."""
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": _schema_to_json(tool.parameters, custom_serializer),
        },
    }


def _content_to_message(content: conversation.Content) -> dict:
    """Turn one chat-log entry into an OpenAI-style message."""
    if content.role == "tool_result":
        # Home Assistant 2026.10+ wraps the data in a ToolResult (`.result`);
        # older versions store the dict directly (`.tool_result`).
        result = getattr(content, "result", None)
        data = result.data if result is not None else content.tool_result
        return {
            "role": "tool",
            "tool_call_id": content.tool_call_id,
            "content": json.dumps(data, default=str),
        }
    message: dict[str, Any] = {"role": content.role, "content": content.content or ""}
    if content.role == "assistant" and content.tool_calls:
        message["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.tool_name,
                    "arguments": json.dumps(call.tool_args, default=str),
                },
            }
            for call in content.tool_calls
        ]
    return message


class WarmindAgent(conversation.ConversationEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = conversation.ConversationEntityFeature.CONTROL

    def __init__(self, entry: ConfigEntry, runtime: Runtime) -> None:
        self._entry = entry
        self._runtime = runtime
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="llama.cpp",
            model="llama-server",
            entry_type=dr.DeviceEntryType.SERVICE,
        )

    @property
    def supported_languages(self) -> str:
        return MATCH_ALL

    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        options = self._entry.options
        try:
            await chat_log.async_provide_llm_data(
                user_input.as_llm_context(DOMAIN),
                [LLM_API_ID],
                options.get(CONF_PROMPT) or DEFAULT_PROMPT,
                user_input.extra_system_prompt,
            )
        except conversation.ConverseError as err:
            return err.as_conversation_result()

        tools = None
        if chat_log.llm_api:
            tools = [
                _tool_to_openai(tool, chat_log.llm_api.custom_serializer)
                for tool in chat_log.llm_api.tools
            ]

        for _round in range(MAX_TOOL_ROUNDS):
            try:
                reply = await self._runtime.client.chat(
                    [_content_to_message(c) for c in chat_log.content],
                    tools,
                    temperature=options.get(CONF_TEMPERATURE, DEFAULT_TEMPERATURE),
                    max_tokens=int(options.get(CONF_MAX_TOKENS, DEFAULT_MAX_TOKENS)),
                )
            except LlamaLoadingError as err:
                raise HomeAssistantError(
                    "The language model is still loading. Try again in a minute."
                ) from err
            except LlamaError as err:
                raise HomeAssistantError(f"The language model is unavailable: {err}") from err

            tool_calls = [
                llm.ToolInput(id=call.id, tool_name=call.name, tool_args=call.arguments)
                for call in reply.tool_calls
            ]
            # Adding the assistant message makes Home Assistant run any tool
            # calls in it. The results are appended to the chat log for us.
            async for _result in chat_log.async_add_assistant_content(
                conversation.AssistantContent(
                    agent_id=user_input.agent_id,
                    content=reply.content or None,
                    tool_calls=tool_calls or None,
                )
            ):
                pass
            if not chat_log.unresponded_tool_results:
                break

        return conversation.async_get_result_from_chat_log(user_input, chat_log)
