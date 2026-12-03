"""A small client for llama.cpp's ``llama-server`` (OpenAI-compatible API).

Warmind Network only ever talks to ``llama-server`` over HTTP. Whether that server
spreads the model over several GPUs with ``--rpc`` is invisible from here.

Start llama-server with ``--jinja`` so the model's chat template can emit
tool calls.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)


class LlamaError(Exception):
    """The server could not be reached or returned an error."""


class LlamaAuthError(LlamaError):
    """The API key was rejected."""


class LlamaLoadingError(LlamaError):
    """The server is up but still loading its model. Try again shortly."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ChatReply:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)


class LlamaClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float = 120,
    ) -> None:
        self._session = session
        self._base = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._model = model
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def _request(self, method: str, path: str, payload: dict | None = None) -> Any:
        try:
            async with self._session.request(
                method,
                f"{self._base}{path}",
                json=payload,
                headers=self._headers,
                timeout=self._timeout,
                allow_redirects=False,  # a redirect could point off the local network
            ) as response:
                if response.status in (401, 403):
                    raise LlamaAuthError("llama-server rejected the API key")
                if 300 <= response.status < 400:
                    raise LlamaError("llama-server tried to redirect; refusing to follow")
                if response.status >= 400:
                    body = (await response.text())[:300]
                    # While a model loads, llama-server answers every request
                    # with 503 and the message "Loading model".
                    if response.status == 503 and "Loading model" in body:
                        raise LlamaLoadingError("llama-server is still loading the model")
                    raise LlamaError(f"llama-server returned {response.status}: {body}")
                return await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as err:
            raise LlamaError(f"Cannot reach llama-server: {err!r}") from err

    async def models(self) -> list[str]:
        """Model names the server reports. Also used as the connection test."""
        data = await self._request("GET", "/v1/models")
        return [m["id"] for m in data.get("data", []) if "id" in m]

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        *,
        temperature: float = 0.2,
        max_tokens: int = 1024,
    ) -> ChatReply:
        payload: dict[str, Any] = {
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if self._model:
            payload["model"] = self._model
        if tools:
            payload["tools"] = tools
        data = await self._request("POST", "/v1/chat/completions", payload)
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as err:
            raise LlamaError("Unexpected response from llama-server") from err

        calls: list[ToolCall] = []
        for index, raw in enumerate(message.get("tool_calls") or []):
            function = raw.get("function") or {}
            arguments = function.get("arguments") or {}
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except json.JSONDecodeError:
                    # Leave it empty: argument validation will tell the model
                    # exactly what is missing and it can try again.
                    _LOGGER.warning("Model sent malformed tool arguments")
                    arguments = {}
            if not isinstance(arguments, dict):
                arguments = {}
            calls.append(
                ToolCall(
                    id=raw.get("id") or f"call_{index}",
                    name=function.get("name", ""),
                    arguments=arguments,
                )
            )
        content = _THINK_BLOCK.sub("", message.get("content") or "").strip()
        return ChatReply(content=content, tool_calls=calls)
