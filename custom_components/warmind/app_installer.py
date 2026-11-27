"""Install the "Warmind llama-server" app for you (Home Assistant OS only).

Used by the setup screens, so that setting up Warmind Network is: enter your
GPU machines, wait for the install, done.

It asks Home Assistant's Supervisor to do three things, each of which you
could do by hand in the App store:

1. add this project's repository to the App store,
2. install the Warmind llama-server app from it,
3. save your GPU machine addresses in the app's configuration.

It never starts the app: there is no model yet. You choose one in the panel.
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers.hassio import is_hassio

from .model_manager import APP_SLUG_SUFFIX, MAX_GPU_MACHINES, clean_gpu_address

_LOGGER = logging.getLogger(__name__)

# The repository the app is installed from. If you fork this project and
# publish your own copy, change this to your repository.
APP_REPOSITORY = "https://github.com/An-nym-us/warmind-network"
APP_PORT = 8080


class AppInstallError(Exception):
    """The app could not be installed. The message is shown to the person."""


def parse_gpu_machines(text: str) -> list[str]:
    """Turn "192.168.0.155, 192.168.0.156" into a checked list.

    Raises ValueError naming the first entry that is not a usable address.
    """
    machines = []
    for item in (text or "").replace(";", ",").replace("\n", ",").split(","):
        if item.strip():
            machines.append(clean_gpu_address(item))
    if len(machines) > MAX_GPU_MACHINES:
        raise ValueError("too many addresses")
    return machines


def _same_repository(a: str, b: str) -> bool:
    def tidy(url: str) -> str:
        return url.strip().lower().removesuffix("/").removesuffix(".git")

    return tidy(a) == tidy(b)


def _find(addons) -> str | None:
    return next((a.slug for a in addons if a.slug.endswith(APP_SLUG_SUFFIX)), None)


async def async_install_app(hass: HomeAssistant, gpu_machines: list[str]) -> str:
    """Install the app if needed, save the GPU machines, return its address."""
    if not is_hassio(hass):
        raise AppInstallError("This needs Home Assistant OS.")
    from aiohasupervisor import SupervisorError
    from aiohasupervisor.models import AddonsOptions, StoreAddRepository

    from homeassistant.components.hassio import (
        get_supervisor_client,
        hostname_from_addon_slug,
    )

    client = get_supervisor_client(hass)
    try:
        slug = _find(await client.addons.list())
        if slug is None:
            repositories = await client.store.repositories_list()
            if not any(_same_repository(r.source, APP_REPOSITORY) for r in repositories):
                await client.store.add_repository(
                    StoreAddRepository(repository=APP_REPOSITORY)
                )
            slug = _find(await client.store.addons_list())
            if slug is None:
                raise AppInstallError(
                    "the app was not found in the App store after adding the repository"
                )
            # This builds llama.cpp on your machine and can take many minutes.
            await client.store.install_addon(slug)

        if gpu_machines:
            info = await client.addons.addon_info(slug)
            options = {**(info.options or {}), "rpc_servers": gpu_machines}
            await client.addons.set_addon_options(slug, AddonsOptions(config=options))
    except SupervisorError as err:
        _LOGGER.warning("Installing the Warmind llama-server app failed: %s", err)
        raise AppInstallError(str(err) or type(err).__name__) from err

    return f"http://{hostname_from_addon_slug(slug)}:{APP_PORT}"
