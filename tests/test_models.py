"""Tests for model search, download and the panel's "Model server" commands.

Hugging Face is replaced by a small fake server on localhost, and the
Supervisor by a fake object, so nothing here touches the internet.
"""

import asyncio
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, PropertyMock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.setup import async_setup_component

from custom_components.warmind.const import DOMAIN
from custom_components.warmind.core.hub import (
    HubClient,
    HubError,
    ModelFile,
    check_repo,
    safe_file_name,
)
from custom_components.warmind.core.llama_client import LlamaClient
from custom_components.warmind.runtime import get_runtime

MODEL_BYTES = bytes(range(256)) * 4000  # about 1 MB of "model"
MODEL_SHA = hashlib.sha256(MODEL_BYTES).hexdigest()
REPO = "acme/Tiny-GGUF"
NAME = "tiny-Q4_K_M.gguf"


@pytest.fixture
async def hub(socket_enabled):
    """A fake Hugging Face. ``state`` lets a test change how it behaves."""
    state = {"requests": [], "ignore_range": False, "corrupt": False, "stall": None,
             "extra": b"", "huge": False, "redirect": None}

    async def search(request):
        state["requests"].append(dict(request.query))
        if state["huge"]:
            return web.Response(body=b"[" + b" " * 9_000_000 + b"]", content_type="application/json")
        return web.json_response(
            [
                {"id": REPO, "downloads": 5000, "likes": 12},
                {"id": "bad id with spaces", "downloads": 1},
                {"id": "acme/Other-GGUF", "downloads": 10, "likes": None},
            ]
        )

    async def tree(request):
        return web.json_response(
            [
                {"type": "file", "path": "README.md", "size": 10},
                {"type": "directory", "path": "sub"},
                {
                    "type": "file",
                    "path": "tiny-Q8_0.gguf",
                    "size": 136,
                    "lfs": {"oid": "f" * 64, "size": 9_000_000},
                },
                {
                    "type": "file",
                    "path": NAME,
                    "size": 136,
                    "lfs": {"oid": MODEL_SHA, "size": len(MODEL_BYTES)},
                },
                {"type": "file", "path": "mmproj-tiny-F16.gguf", "size": 5},
                {"type": "file", "path": "big-00001-of-00003.gguf", "size": 5},
                {"type": "file", "path": "sub/../../evil.gguf", "size": 5},
            ]
        )

    async def cdn(request):
        state["requests"].append({"cdn": True})
        return web.Response(body=MODEL_BYTES)

    async def resolve(request):
        if state["redirect"]:
            raise web.HTTPFound(state["redirect"])
        body = MODEL_BYTES + state["extra"]
        if state["corrupt"]:
            body = b"X" + body[1:]
        start = 0
        header = request.headers.get("Range")
        state["requests"].append({"range": header})
        if header and not state["ignore_range"]:
            start = int(header.removeprefix("bytes=").removesuffix("-"))
        response = web.StreamResponse(status=206 if start else 200)
        await response.prepare(request)
        if state["stall"] is not None:  # send a little, then hang until cancelled
            await response.write(body[start : start + state["stall"]])
            await asyncio.sleep(3600)
        await response.write(body[start:])
        return response

    app = web.Application()
    app.router.add_get("/api/models", search)
    app.router.add_get("/api/models/{owner}/{name}/tree/main", tree)
    app.router.add_get("/{owner}/{name}/resolve/main/{path:.*}", resolve)
    app.router.add_get("/cdn/file", cdn)
    server = TestServer(app)
    await server.start_server()
    async with aiohttp.ClientSession() as session:
        yield HubClient(session, str(server.make_url(""))), state
    await server.close()


def run_blocking(func, *args):
    return asyncio.to_thread(func, *args)


def ignore(done):
    return None


TINY = ModelFile(NAME, NAME, len(MODEL_BYTES), MODEL_SHA, "Q4_K_M")


# ---- names --------------------------------------------------------------------


@pytest.mark.parametrize("repo", ["acme", "a/b/c", "../etc/passwd", "a b/c", "a/..", ""])
def test_bad_repo_names_are_refused(repo):
    with pytest.raises(HubError):
        check_repo(repo)


@pytest.mark.parametrize(
    "path",
    ["model.bin", "../model.gguf", "a/../../model.gguf", ".hidden.gguf", "x y.gguf", ""],
)
def test_bad_file_names_are_refused(path):
    with pytest.raises(HubError):
        safe_file_name(path)


def test_file_in_a_subfolder_is_saved_flat():
    assert safe_file_name("quants/model-Q4_K_M.gguf") == "model-Q4_K_M.gguf"


# ---- search and listing ----------------------------------------------------------


async def test_search(hub):
    client, state = hub
    assert await client.search("  ") == []
    results = await client.search("tiny")
    assert results == [
        {"repo": REPO, "downloads": 5000, "likes": 12},
        {"repo": "acme/Other-GGUF", "downloads": 10, "likes": 0},
    ]
    assert state["requests"][0]["filter"] == "gguf"
    assert state["requests"][0]["search"] == "tiny"


async def test_file_listing_hides_what_cannot_be_used(hub):
    client, _ = hub
    listing = await client.files(REPO)
    assert [f["name"] for f in listing["files"]] == [NAME, "tiny-Q8_0.gguf"]
    assert listing["files"][0] == {
        "path": NAME,
        "name": NAME,
        "size": len(MODEL_BYTES),
        "sha256": MODEL_SHA,
        "quant": "Q4_K_M",
    }
    assert listing["skipped"] == 3  # vision file, split file, path-traversal name
    with pytest.raises(HubError):
        await client.find_file(REPO, "sub/../../evil.gguf")


# ---- download ----------------------------------------------------------------------


async def test_download_verifies_and_renames(hub, tmp_path):
    client, _ = hub
    seen = []
    target = await client.download(REPO, TINY, tmp_path, seen.append, run_blocking)
    assert target == tmp_path / NAME
    assert target.read_bytes() == MODEL_BYTES
    assert seen[0] == 0 and seen[-1] == len(MODEL_BYTES)
    assert not (tmp_path / f"{NAME}.part").exists()


async def test_download_resumes(hub, tmp_path):
    client, state = hub
    (tmp_path / f"{NAME}.part").write_bytes(MODEL_BYTES[:300_000])
    target = await client.download(REPO, TINY, tmp_path, ignore, run_blocking)
    assert target.read_bytes() == MODEL_BYTES
    assert state["requests"][-1] == {"range": "bytes=300000-"}


async def test_download_restarts_if_server_ignores_resume(hub, tmp_path):
    client, state = hub
    state["ignore_range"] = True
    (tmp_path / f"{NAME}.part").write_bytes(MODEL_BYTES[:300_000])
    target = await client.download(REPO, TINY, tmp_path, ignore, run_blocking)
    assert target.read_bytes() == MODEL_BYTES


async def test_corrupt_download_is_deleted(hub, tmp_path):
    client, state = hub
    state["corrupt"] = True
    with pytest.raises(HubError, match="Checksum"):
        await client.download(REPO, TINY, tmp_path, ignore, run_blocking)
    assert list(tmp_path.iterdir()) == []


async def test_corrupt_partial_file_is_caught(hub, tmp_path):
    client, _ = hub
    (tmp_path / f"{NAME}.part").write_bytes(b"garbage!" * 100)
    with pytest.raises(HubError, match="Checksum"):
        await client.download(REPO, TINY, tmp_path, ignore, run_blocking)
    assert list(tmp_path.iterdir()) == []


async def test_download_refuses_more_data_than_expected(hub, tmp_path):
    client, state = hub
    state["extra"] = b"!" * 5000
    with pytest.raises(HubError, match="more data"):
        await client.download(REPO, TINY, tmp_path, ignore, run_blocking)
    assert list(tmp_path.iterdir()) == []


async def test_redirects_are_only_followed_to_hugging_face(hub, tmp_path):
    client, state = hub
    # Same server, different path: followed (this is how the real download works).
    state["redirect"] = "/cdn/file"
    target = await client.download(REPO, TINY, tmp_path, ignore, run_blocking)
    assert target.read_bytes() == MODEL_BYTES and state["requests"][-1] == {"cdn": True}
    target.unlink()

    for elsewhere in (
        "https://evil.example.com/model.gguf",
        "http://192.168.1.1/admin",  # must not be usable to poke at your own network
        "https://huggingface.co.evil.example.com/x",
        "http://cdn.hf.co/x",  # right domain, but not HTTPS
    ):
        state["redirect"] = elsewhere
        with pytest.raises(HubError, match="outside huggingface.co"):
            await client.download(REPO, TINY, tmp_path, ignore, run_blocking)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://us.aws.cdn.hf.co/xet-bridge-us/abc", True),
        ("https://cdn-lfs.huggingface.co/repos/x", True),
        ("https://huggingface.co/api/models", True),
        ("http://us.aws.cdn.hf.co/x", False),
        ("https://evilhf.co/x", False),
        ("https://hf.co.evil.com/x", False),
        ("https://example.com/huggingface.co", False),
        ("ftp://huggingface.co/x", False),
    ],
)
def test_redirect_allowlist(url, allowed):
    assert HubClient(None)._redirect_allowed(url) is allowed


async def test_oversized_answer_is_refused(hub):
    client, state = hub
    state["huge"] = True
    with pytest.raises(HubError, match="unexpectedly large"):
        await client.search("tiny")


# ---- inside Home Assistant ----------------------------------------------------------


class FakeSupervisor:
    """Just enough of the Supervisor's app API."""

    def __init__(self):
        self.options = {"rpc_servers": [], "model": "", "context_size": 16384, "api_key": ""}
        self.state = "stopped"
        self.calls = []
        self.addons = self
        self.store = self
        self.version = "0.1.1"
        self.latest = "0.1.1"
        self.update_gate = None  # set to an asyncio.Event to hold an update open
        self.update_fails = False

    async def list(self):
        return [
            SimpleNamespace(slug="core_mosquitto"),
            SimpleNamespace(slug="a1b2c3d4_warmind_llama"),
        ]

    async def addon_info(self, slug):
        return SimpleNamespace(
            state=self.state, options=self.options, version=self.version,
            version_latest=self.latest, update_available=self.version != self.latest,
        )

    async def reload(self):
        self.calls.append(("reload",))
        self.latest = "0.1.2"

    async def update_addon(self, slug, options):
        self.calls.append(("update", slug, options.backup))
        if self.update_gate is not None:
            await self.update_gate.wait()
        if self.update_fails:
            raise RuntimeError("build failed")
        self.version = self.latest

    async def set_addon_options(self, slug, options):
        self.calls.append(("options", slug))
        self.options = options.config

    async def start_addon(self, slug):
        self.calls.append(("start", slug))

    async def restart_addon(self, slug):
        self.calls.append(("restart", slug))

    async def stop_addon(self, slug):
        self.calls.append(("stop", slug))
        self.state = "stopped"


APP = "a1b2c3d4_warmind_llama"


@pytest.fixture
async def manager(hass, enable_custom_integrations, hub, tmp_path):
    client, state = hub
    assert await async_setup_component(hass, "homeassistant", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Warmind Network",
        data={CONF_URL: "http://127.0.0.1:8080", CONF_API_KEY: None, "allow_remote": False},
        options={"enabled_modules": ["home"]},
    )
    entry.add_to_hass(hass)
    supervisor = FakeSupervisor()
    base = "custom_components.warmind.model_manager"
    with (
        patch.object(LlamaClient, "models", AsyncMock(return_value=["tiny"])),
        patch(
            f"{base}.ModelManager.models_dir",
            new_callable=PropertyMock,
            return_value=tmp_path / "models",
        ),
        patch(f"{base}.is_hassio", return_value=True),
        patch(f"{base}.ModelManager._supervisor", return_value=supervisor),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        models = get_runtime(hass).models
        models.hub = client
        yield models, supervisor, state, entry
        await models.async_unload()


async def _wait_for(models, name, wanted):
    states = {}
    for _ in range(300):
        states = {d["name"]: d["state"] for d in (await models.status())["downloads"]}
        if states.get(name) == wanted:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"{name} never reached {wanted}: {states}")


async def test_search_download_and_switch_model_from_the_panel(hass, manager, hass_ws_client):
    models, supervisor, _, _ = manager
    ws = await hass_ws_client(hass)

    async def call(**message):
        await ws.send_json_auto_id(message)
        return await ws.receive_json()

    found = await call(type="warmind/models/search", query="tiny")
    assert found["result"][0]["repo"] == REPO
    files = await call(type="warmind/models/files", repo=REPO)
    assert files["result"]["files"][0]["quant"] == "Q4_K_M"

    started = await call(type="warmind/models/download", repo=REPO, path=NAME)
    assert started["result"]["total"] == len(MODEL_BYTES)
    await _wait_for(models, NAME, "done")

    status = (await call(type="warmind/server/status"))["result"]
    assert status["files"] == [{"name": NAME, "size": len(MODEL_BYTES), "partial": False}]
    assert status["app"] == {
        "slug": APP, "state": "stopped", "rpc_servers": [], "model": "",
        "version": "0.1.1", "latest": "0.1.1", "update_available": False,
        "updating": False, "update_error": "",
    }
    assert status["server"] == {"reachable": True, "loading": False, "models": ["tiny"]}

    applied = await call(
        type="warmind/server/apply",
        rpc_servers=["192.168.1.21", " 192.168.1.22:50053 "],
        model=NAME,
    )
    assert applied["success"], applied
    assert supervisor.options == {
        "rpc_servers": ["192.168.1.21", "192.168.1.22:50053"],
        "model": NAME,
        "context_size": 16384,  # options we do not manage are kept
        "api_key": "",
    }
    assert supervisor.calls == [("options", APP), ("start", APP)]

    # Now it is running: applying again restarts it, and the model in use
    # cannot be deleted.
    supervisor.state = "started"
    await call(type="warmind/server/apply", rpc_servers=["192.168.1.21"], model=NAME)
    assert supervisor.calls[-1] == ("restart", APP)
    refused = await call(type="warmind/models/delete", name=NAME)
    assert refused["success"] is False and "in use" in refused["error"]["message"]


async def test_status_tells_loading_from_not_answering(manager):
    from custom_components.warmind.core.llama_client import LlamaError, LlamaLoadingError

    models, *_ = manager
    with patch.object(LlamaClient, "models", AsyncMock(side_effect=LlamaLoadingError("loading"))):
        assert (await models.status())["server"] == {
            "reachable": False, "loading": True, "models": []
        }
    with patch.object(LlamaClient, "models", AsyncMock(side_effect=LlamaError("refused"))):
        assert (await models.status())["server"] == {
            "reachable": False, "loading": False, "models": []
        }


async def test_stop_unloads_the_model_so_it_can_be_deleted(manager, tmp_path):
    models, supervisor, *_ = manager
    folder = tmp_path / "models"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "old.gguf").write_bytes(b"x")
    supervisor.options["model"] = "old.gguf"
    supervisor.state = "started"

    with pytest.raises(HubError, match="in use"):
        await models.delete("old.gguf")
    assert await models.stop() == {"stopped": True}
    assert supervisor.calls[-1] == ("stop", APP)
    await models.delete("old.gguf")
    assert not (folder / "old.gguf").exists()

    # Stopping a server that is already stopped is not an error, and does nothing.
    before = list(supervisor.calls)
    await models.stop()
    assert supervisor.calls == before


async def test_app_update_from_the_panel(hass, manager):
    import asyncio

    models, supervisor, *_ = manager
    # Nothing to do while it is up to date.
    with pytest.raises(HubError, match="already up to date"):
        await models.update_app()

    status = await models.check_updates()
    assert supervisor.calls[-1] == ("reload",)
    assert status["app"]["update_available"] and status["app"]["latest"] == "0.1.2"

    # The update runs in the background; status reports it meanwhile.
    supervisor.update_gate = asyncio.Event()
    assert await models.update_app() == {"updating": True}
    await asyncio.sleep(0)
    assert (await models.status())["app"]["updating"]
    with pytest.raises(HubError, match="already being updated"):
        await models.update_app()
    supervisor.update_gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert supervisor.calls[-1] == ("update", APP, False)
    app = (await models.status())["app"]
    assert app["version"] == "0.1.2" and not app["updating"] and not app["update_available"]

    # A failed update is reported, not swallowed.
    supervisor.latest, supervisor.update_fails, supervisor.update_gate = "0.1.3", True, None
    await models.update_app()
    await hass.async_block_till_done(wait_background_tasks=True)
    app = (await models.status())["app"]
    assert app["version"] == "0.1.2" and "failed" in app["update_error"]


async def test_apply_refuses_bad_input(manager):
    models, supervisor, _, _ = manager
    for servers, model in (
        ([], ""),
        (["192.168.1.21; rm -rf /"], ""),
        (["192.168.1.21"], "not-downloaded.gguf"),
        (["192.168.1.21"], "../../etc/passwd"),
        (["$(reboot)"], ""),
    ):
        with pytest.raises(HubError):
            await models.apply(servers, model)
    assert supervisor.calls == []


async def test_cancel_keeps_the_partial_file_and_delete_removes_it(manager):
    models, _, state, _ = manager
    state["stall"] = 100_000
    await models.start_download(REPO, NAME)
    with pytest.raises(HubError, match="already downloading"):
        await models.start_download(REPO, NAME)
    for _ in range(300):
        if (await models.status())["downloads"][0]["done"] >= 100_000:
            break
        await asyncio.sleep(0.02)
    assert models.cancel(NAME) is True
    await _wait_for(models, NAME, "cancelled")
    status = await models.status()
    assert status["files"] == [{"name": NAME, "size": 100_000, "partial": True}]

    await models.delete(NAME)
    assert (await models.status())["files"] == []
    assert models.cancel(NAME) is False


async def test_only_a_few_downloads_at_once(manager):
    models, _, state, _ = manager
    state["stall"] = 1000
    with patch("custom_components.warmind.model_manager.MAX_DOWNLOADS", 1):
        await models.start_download(REPO, NAME)
        with pytest.raises(HubError, match="already running"):
            await models.start_download(REPO, "tiny-Q8_0.gguf")


async def test_downloads_can_be_switched_off(hass, manager):
    models, _, state, entry = manager
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "allow_downloads": False}
    )
    before = len(state["requests"])
    for attempt in (models.search, models.files):
        with pytest.raises(HubError, match="switched off"):
            await attempt("tiny")
    with pytest.raises(HubError, match="switched off"):
        await models.start_download(REPO, NAME)
    assert len(state["requests"]) == before  # nothing went out
    assert (await models.status())["downloads_allowed"] is False


async def test_refuses_download_when_disk_is_full(manager):
    models, *_ = manager
    with patch(
        "custom_components.warmind.model_manager.shutil.disk_usage",
        return_value=SimpleNamespace(free=1000),
    ):
        with pytest.raises(HubError, match="disk space"):
            await models.start_download(REPO, NAME)
