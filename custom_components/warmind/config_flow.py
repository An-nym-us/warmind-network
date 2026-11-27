"""Setup screens: connect to llama-server, then tune options."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import urlsplit

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.hassio import is_hassio
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    TemplateSelector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ALLOW_DOWNLOADS,
    CONF_ALLOW_REMOTE,
    CONF_AUTO_ALLOW,
    CONF_ENABLED_MODULES,
    CONF_GUARDED,
    CONF_MAX_TOKENS,
    CONF_MODEL,
    CONF_PROMPT,
    CONF_RATE_LIMIT,
    CONF_TEMPERATURE,
    DEFAULT_AUTO_ALLOW,
    DEFAULT_MAX_TOKENS,
    DEFAULT_MODULES,
    DEFAULT_PROMPT,
    DEFAULT_RATE_LIMIT,
    DEFAULT_TEMPERATURE,
    DOMAIN,
)
from .app_installer import AppInstallError, async_install_app, parse_gpu_machines
from .core.llama_client import LlamaAuthError, LlamaClient, LlamaError
from .core.netguard import url_is_local

_LOGGER = logging.getLogger(__name__)

CONF_GPU_MACHINES = "gpu_machines"
RPC_PORT = 50052  # ggml-rpc-server's default port, on the GPU machines

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_URL, default="http://192.168.1.10:8080"): TextSelector(
            TextSelectorConfig(type=TextSelectorType.URL)
        ),
        vol.Optional(CONF_API_KEY): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        vol.Required(CONF_ALLOW_REMOTE, default=False): bool,
    }
)


# Where the "Warmind llama-server" add-on listens. Its host name is its slug
# with dashes; the slug's prefix depends on where the add-on was installed from.
ADDON_SLUG_SUFFIX = "warmind_llama"
ADDON_PORT = 8080


class WarmindConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    _found_url: str | None = None
    _gpu_machines: list[str] = []
    _install_task: asyncio.Task | None = None
    _install_error: str = ""

    async def _find_server(self) -> tuple[str | None, bool]:
        """Look for a llama-server we can use without asking any questions.

        Returns (address, is it answering?). Tries the Warmind llama-server
        add-on first, then this machine. Only fixed, local names are tried;
        nothing is scanned.

        If the add-on is installed but not running yet (a fresh install has no
        model), its address is still returned: you finish setting it up in the
        panel afterwards.
        """
        installed = []
        try:
            from homeassistant.components.hassio import (
                get_addons_info,
                hostname_from_addon_slug,
            )

            for slug in get_addons_info(self.hass) or {}:
                if slug.endswith(ADDON_SLUG_SUFFIX):
                    installed.append(hostname_from_addon_slug(slug))
        except (ImportError, HomeAssistantError):
            # Not a Home Assistant OS install, or the Supervisor is not ready
            # yet. Either way, carry on with the fixed names below.
            pass

        session = async_get_clientsession(self.hass)
        for host in dict.fromkeys([*installed, "local-warmind-llama", "127.0.0.1"]):
            url = f"http://{host}:{ADDON_PORT}"
            try:
                await LlamaClient(session, url, timeout=3).models()
            except LlamaError:
                continue
            return url, True
        if installed:
            return f"http://{installed[0]}:{ADDON_PORT}", False
        return None, False

    def _create(self, url: str, api_key: str | None, allow_remote: bool) -> ConfigFlowResult:
        return self.async_create_entry(
            title="Warmind Network",
            data={CONF_URL: url, CONF_API_KEY: api_key, CONF_ALLOW_REMOTE: allow_remote},
            options={CONF_ENABLED_MODULES: DEFAULT_MODULES},
        )

    async def async_step_found(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """A server was found automatically: one click to accept it."""
        if self._found_url is None:
            return await self.async_step_user()
        if user_input is not None:
            return self._create(self._found_url, None, False)
        return self.async_show_form(
            step_id="found", description_placeholders={"url": self._found_url}
        )

    async def async_step_app_installed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The add-on is installed but has no model yet: finish in the panel."""
        if self._found_url is None:
            return await self.async_step_user()
        if user_input is not None:
            return self._create(self._found_url, None, False)
        return self.async_show_form(step_id="app_installed")

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Work out which setup path applies. Nothing is asked here."""
        found, answering = await self._find_server()
        if found:
            self._found_url = found
            if answering:
                return await self.async_step_found()
            return await self.async_step_app_installed()
        if is_hassio(self.hass):
            # Home Assistant OS, no model server yet: offer to install the
            # app, or to point at a llama-server you run yourself.
            return self.async_show_menu(
                step_id="user", menu_options=["gpu_machines", "manual"]
            )
        return await self.async_step_manual()

    async def async_step_gpu_machines(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the GPU machines, then install the model server app."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                self._gpu_machines = parse_gpu_machines(user_input.get(CONF_GPU_MACHINES, ""))
            except ValueError:
                errors[CONF_GPU_MACHINES] = "bad_address"
            else:
                return await self.async_step_install_app()
        return self.async_show_form(
            step_id="gpu_machines",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Optional(CONF_GPU_MACHINES): str}), user_input
            ),
            errors=errors,
        )

    async def async_step_install_app(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show a spinner while the Supervisor installs the app."""
        if self._install_task is None:
            self._install_task = self.hass.async_create_task(
                async_install_app(self.hass, self._gpu_machines)
            )
        if not self._install_task.done():
            return self.async_show_progress(
                step_id="install_app",
                progress_action="install_app",
                progress_task=self._install_task,
            )
        try:
            self._found_url = self._install_task.result()
        except AppInstallError as err:
            self._install_error = str(err)
            return self.async_show_progress_done(next_step_id="install_failed")
        except Exception:  # noqa: BLE001 - show a message, not a stack trace
            _LOGGER.exception("Unexpected error installing the model server app")
            self._install_error = "unexpected error, see the Home Assistant log"
            return self.async_show_progress_done(next_step_id="install_failed")
        finally:
            self._install_task = None
        return self.async_show_progress_done(next_step_id="install_finished")

    async def async_step_install_finished(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the "almost there" screen after the install.

        When the install finishes very quickly, Home Assistant hands this step
        the input from the GPU machines form. Ignore it, so the screen is
        always shown and never skipped by accident.
        """
        return await self.async_step_app_installed()

    async def async_step_install_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_abort(
            reason="install_failed",
            description_placeholders={"error": self._install_error},
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Connect to a llama-server you run yourself."""
        errors: dict[str, str] = {}
        if user_input is not None:
            url = user_input[CONF_URL].strip().rstrip("/")
            api_key = user_input.get(CONF_API_KEY) or None
            try:
                port = urlsplit(url).port
            except ValueError:
                port = None
            # The offline guard: refuse an address outside your own network
            # unless you tick the box and take that decision yourself.
            is_local = await self.hass.async_add_executor_job(url_is_local, url)
            if port == RPC_PORT:
                # A common mix-up: that is a GPU machine, not llama-server.
                errors["base"] = "looks_like_rpc"
            elif not is_local and not user_input[CONF_ALLOW_REMOTE]:
                errors["base"] = "not_local"
            else:
                client = LlamaClient(async_get_clientsession(self.hass), url, api_key)
                try:
                    await client.models()
                except LlamaAuthError:
                    errors["base"] = "invalid_auth"
                except LlamaError:
                    errors["base"] = "cannot_connect"
                else:
                    return self._create(url, api_key, user_input[CONF_ALLOW_REMOTE])
        return self.async_show_form(
            step_id="manual",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return WarmindOptionsFlow()


class WarmindOptionsFlow(OptionsFlow):
    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        from . import discover_user_modules  # avoid a circular import

        user_modules = await self.hass.async_add_executor_job(
            discover_user_modules, self.hass
        )
        schema = vol.Schema(
            {
                vol.Optional(CONF_MODEL): str,
                vol.Optional(CONF_PROMPT): TemplateSelector(),
                vol.Required(CONF_ENABLED_MODULES): SelectSelector(
                    SelectSelectorConfig(
                        options=[*DEFAULT_MODULES, *user_modules], multiple=True
                    )
                ),
                vol.Optional(CONF_GUARDED): EntitySelector(
                    EntitySelectorConfig(multiple=True)
                ),
                vol.Required(CONF_AUTO_ALLOW): SelectSelector(
                    SelectSelectorConfig(
                        options=["control", "read"], translation_key=CONF_AUTO_ALLOW
                    )
                ),
                vol.Required(CONF_ALLOW_DOWNLOADS): bool,
                vol.Required(CONF_RATE_LIMIT): NumberSelector(
                    NumberSelectorConfig(min=5, max=120, step=1, mode=NumberSelectorMode.BOX)
                ),
                vol.Required(CONF_TEMPERATURE): NumberSelector(
                    NumberSelectorConfig(min=0, max=1.5, step=0.05)
                ),
                vol.Required(CONF_MAX_TOKENS): NumberSelector(
                    NumberSelectorConfig(min=64, max=8192, step=1, mode=NumberSelectorMode.BOX)
                ),
            }
        )
        current = {
            CONF_PROMPT: DEFAULT_PROMPT,
            CONF_ENABLED_MODULES: DEFAULT_MODULES,
            CONF_AUTO_ALLOW: DEFAULT_AUTO_ALLOW,
            CONF_ALLOW_DOWNLOADS: True,
            CONF_RATE_LIMIT: DEFAULT_RATE_LIMIT,
            CONF_TEMPERATURE: DEFAULT_TEMPERATURE,
            CONF_MAX_TOKENS: DEFAULT_MAX_TOKENS,
            **self.config_entry.options,
        }
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, current),
        )
