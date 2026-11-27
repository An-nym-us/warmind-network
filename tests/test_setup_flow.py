"""Tests for the setup screens on Home Assistant OS: enter GPU machines, and
Warmind Network installs the model server app through the Supervisor."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from aiohasupervisor import SupervisorError

from homeassistant.const import CONF_URL
from homeassistant.setup import async_setup_component

from custom_components.warmind.app_installer import APP_REPOSITORY, parse_gpu_machines
from custom_components.warmind.const import DOMAIN
from custom_components.warmind.core.llama_client import LlamaClient, LlamaError

APP = "a1b2c3d4_warmind_llama"


class FakeSupervisor:
    """Just enough of the Supervisor's App store API."""

    def __init__(self, *, fail_install=False, installed=()):
        self.calls = []
        self.repositories = []
        self.installed = list(installed)
        self.options = {"rpc_servers": [], "model": "", "context_size": 16384}
        self.fail_install = fail_install
        self.addons = self
        self.store = self

    async def list(self):
        return [SimpleNamespace(slug=slug) for slug in self.installed]

    async def repositories_list(self):
        return [SimpleNamespace(source=url) for url in self.repositories]

    async def add_repository(self, options):
        self.calls.append(("add_repository", options.repository))
        self.repositories.append(options.repository)

    async def addons_list(self):
        return [SimpleNamespace(slug=APP)] if self.repositories else []

    async def install_addon(self, slug):
        if self.fail_install:
            raise SupervisorError("build failed: no space left on device")
        self.calls.append(("install", slug))
        self.installed.append(slug)

    async def addon_info(self, slug):
        return SimpleNamespace(options=self.options, state="stopped")

    async def set_addon_options(self, slug, options):
        self.calls.append(("options", options.config))
        self.options = options.config


@pytest.fixture
async def on_haos(hass, enable_custom_integrations):
    """Home Assistant OS with no model server anywhere yet."""
    assert await async_setup_component(hass, "homeassistant", {})
    supervisor = FakeSupervisor()
    with (
        patch("custom_components.warmind.config_flow.is_hassio", return_value=True),
        patch("custom_components.warmind.app_installer.is_hassio", return_value=True),
        patch(
            "homeassistant.components.hassio.get_supervisor_client",
            return_value=supervisor,
        ),
        patch.object(LlamaClient, "models", AsyncMock(side_effect=LlamaError("nothing running"))),
        patch("custom_components.warmind.url_scope", return_value="unknown"),
    ):
        yield supervisor


async def _wait_for_install(hass, result):
    """Step past the progress spinner."""
    for _ in range(10):
        if result["type"] not in ("progress", "progress_done"):
            return result
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
    raise AssertionError("the install never finished")


async def _start(hass):
    flows = hass.config_entries.flow
    result = await flows.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] == "menu"
    assert result["menu_options"] == ["gpu_machines", "manual"]
    return flows, result["flow_id"]


async def test_enter_gpu_machines_and_the_app_is_installed(hass, on_haos):
    supervisor = on_haos
    flows, flow_id = await _start(hass)
    result = await flows.async_configure(flow_id, {"next_step_id": "gpu_machines"})
    assert result["type"] == "form" and result["step_id"] == "gpu_machines"

    # A typo is caught before anything is installed.
    result = await flows.async_configure(flow_id, {"gpu_machines": "192.168.0.155; rm -rf /"})
    assert result["errors"] == {"gpu_machines": "bad_address"}
    assert supervisor.calls == []

    # Pasted with http:// and the port, as people do: accepted and tidied.
    result = await flows.async_configure(
        flow_id, {"gpu_machines": "http://192.168.0.155:50052/, 192.168.0.156"}
    )
    result = await _wait_for_install(hass, result)
    assert result["type"] == "form" and result["step_id"] == "app_installed"

    result = await flows.async_configure(flow_id, {})
    assert result["type"] == "create_entry"
    assert result["data"][CONF_URL] == "http://a1b2c3d4-warmind-llama:8080"
    await hass.async_block_till_done()

    assert supervisor.calls == [
        ("add_repository", APP_REPOSITORY),
        ("install", APP),
        (
            "options",
            {
                "rpc_servers": ["192.168.0.155:50052", "192.168.0.156"],
                "model": "",
                "context_size": 16384,  # settings we do not manage are kept
            },
        ),
    ]


async def test_gpu_machines_can_be_left_for_later(hass, on_haos):
    supervisor = on_haos
    flows, flow_id = await _start(hass)
    await flows.async_configure(flow_id, {"next_step_id": "gpu_machines"})
    result = await flows.async_configure(flow_id, {})
    result = await _wait_for_install(hass, result)
    assert result["step_id"] == "app_installed"
    assert supervisor.calls == [("add_repository", APP_REPOSITORY), ("install", APP)]
    await flows.async_configure(flow_id, {})
    await hass.async_block_till_done()


async def test_failed_install_explains_what_to_do(hass, on_haos):
    supervisor = on_haos
    supervisor.fail_install = True
    flows, flow_id = await _start(hass)
    await flows.async_configure(flow_id, {"next_step_id": "gpu_machines"})
    result = await flows.async_configure(flow_id, {"gpu_machines": "192.168.0.155"})
    result = await _wait_for_install(hass, result)
    assert result["type"] == "abort" and result["reason"] == "install_failed"
    assert "no space left" in result["description_placeholders"]["error"]
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_gpu_port_typed_as_the_server_address_is_explained(hass, on_haos):
    """The mix-up that prompted this screen: 192.168.0.155:50052 is a GPU
    machine, not llama-server."""
    flows, flow_id = await _start(hass)
    result = await flows.async_configure(flow_id, {"next_step_id": "manual"})
    assert result["type"] == "form" and result["step_id"] == "manual"
    attempts = LlamaClient.models.await_count
    result = await flows.async_configure(
        flow_id, {CONF_URL: "http://192.168.0.155:50052", "allow_remote": False}
    )
    assert result["errors"] == {"base": "looks_like_rpc"}
    assert LlamaClient.models.await_count == attempts  # it did not even try to connect


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", []),
        ("192.168.0.155", ["192.168.0.155"]),
        (" 192.168.0.155 ,192.168.0.156:50053 ", ["192.168.0.155", "192.168.0.156:50053"]),
        ("http://192.168.0.155:50052/", ["192.168.0.155:50052"]),
        ("gpu-one.lan; gpu-two.lan\n", ["gpu-one.lan", "gpu-two.lan"]),
    ],
)
def test_parse_gpu_machines(text, expected):
    assert parse_gpu_machines(text) == expected


@pytest.mark.parametrize("text", ["192.168.0.155 50052", "$(reboot)", "a/b", "1.2.3.4:port"])
def test_parse_gpu_machines_refuses_nonsense(text):
    with pytest.raises(ValueError):
        parse_gpu_machines(text)
