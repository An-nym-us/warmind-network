"""Tests for the llama-server client against a tiny fake server on localhost."""

import json

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.warmind.core.llama_client import (
    LlamaAuthError,
    LlamaClient,
    LlamaError,
    LlamaLoadingError,
)


@pytest.fixture
async def server(socket_enabled):
    seen = {}

    async def models(request):
        if request.headers.get("Authorization") != "Bearer good-key":
            return web.json_response({"error": "nope"}, status=401)
        return web.json_response({"data": [{"id": "qwen"}]})

    async def chat(request):
        seen["body"] = await request.json()
        mode = seen["body"]["messages"][-1]["content"]
        if mode == "broken":
            return web.Response(status=500, text="out of memory")
        if mode == "loading":  # exactly what llama-server sends while a model loads
            return web.json_response(
                {"error": {"message": "Loading model", "type": "unavailable_error", "code": 503}},
                status=503,
            )
        if mode == "busy":
            return web.Response(status=503, text="overloaded")
        if mode == "redirect":
            raise web.HTTPFound("http://example.com/v1/chat/completions")
        message = {"role": "assistant", "content": "<think>hmm</think> Hello there."}
        if mode == "tools":
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": "a", "type": "function",
                     "function": {"name": "home__control", "arguments": json.dumps({"x": 1})}},
                    {"type": "function",
                     "function": {"name": "home__get_state", "arguments": "{not json"}},
                ],
            }
        return web.json_response({"choices": [{"message": message}]})

    app = web.Application()
    app.router.add_get("/v1/models", models)
    app.router.add_post("/v1/chat/completions", chat)
    test_server = TestServer(app)
    await test_server.start_server()
    async with aiohttp.ClientSession() as session:
        yield session, str(test_server.make_url("")), seen
    await test_server.close()


async def test_models_and_auth(server):
    session, url, _ = server
    assert await LlamaClient(session, url, "good-key").models() == ["qwen"]
    with pytest.raises(LlamaAuthError):
        await LlamaClient(session, url, "bad-key").models()


async def test_chat(server):
    session, url, seen = server
    client = LlamaClient(session, url, "good-key", model="qwen")

    reply = await client.chat([{"role": "user", "content": "hi"}])
    assert reply.content == "Hello there." and reply.tool_calls == []
    assert seen["body"]["model"] == "qwen" and "tools" not in seen["body"]

    reply = await client.chat([{"role": "user", "content": "tools"}], [{"type": "function"}])
    assert seen["body"]["tools"] == [{"type": "function"}]
    assert [(c.id, c.name, c.arguments) for c in reply.tool_calls] == [
        ("a", "home__control", {"x": 1}),
        ("call_1", "home__get_state", {}),  # malformed arguments become empty
    ]


async def test_errors(server):
    session, url, _ = server
    client = LlamaClient(session, url, "good-key")
    with pytest.raises(LlamaError, match="500"):
        await client.chat([{"role": "user", "content": "broken"}])
    # "Still loading the model" is its own error, so the panel can say so...
    with pytest.raises(LlamaLoadingError):
        await client.chat([{"role": "user", "content": "loading"}])
    # ...but any other 503 is an ordinary failure.
    with pytest.raises(LlamaError) as other:
        await client.chat([{"role": "user", "content": "busy"}])
    assert not isinstance(other.value, LlamaLoadingError)
    # A redirect is never followed: it could lead off the local network.
    with pytest.raises(LlamaError):
        await client.chat([{"role": "user", "content": "redirect"}])
    with pytest.raises(LlamaError, match="Cannot reach"):
        await LlamaClient(session, "http://127.0.0.1:9", timeout=2).models()
