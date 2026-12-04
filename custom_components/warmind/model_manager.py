"""Model manager: the code behind the panel's "Model server" section.

It does three jobs:

1. Search Hugging Face and download a model file (through ``core/hub.py``).
2. List and delete the model files already on disk.
3. Tell the "Warmind llama-server" app which GPU machines and which model to
   use, and restart it. That goes through Home Assistant's Supervisor, so it
   only works on Home Assistant OS.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.hassio import is_hassio

from .const import CONF_ALLOW_DOWNLOADS
from .core.hub import HubClient, HubError, safe_file_name
from .core.llama_client import LlamaError, LlamaLoadingError

if TYPE_CHECKING:
    from .core.llama_client import LlamaClient

_LOGGER = logging.getLogger(__name__)

APP_SLUG_SUFFIX = "warmind_llama"
# Same rule as the app's own configuration: "192.168.1.21" or "192.168.1.21:50052".
_RPC_ADDRESS = re.compile(r"^[A-Za-z0-9.\-]+(:[0-9]{1,5})?$")
SPARE_BYTES = 2 * 1024**3  # keep this much disk free after a download
MAX_GPU_MACHINES = 16


def clean_gpu_address(text: str) -> str:
    """Tidy one GPU machine address and check it.

    People paste these in many shapes, so "http://192.168.0.155:50052/" is
    accepted and becomes "192.168.0.155:50052". Anything that is not a plain
    host name or IP address, with an optional port, raises ValueError.
    """
    address = text.strip()
    for prefix in ("http://", "https://"):
        if address.lower().startswith(prefix):
            address = address[len(prefix):]
    address = address.rstrip("/")
    if not _RPC_ADDRESS.match(address):
        raise ValueError(text.strip())
    return address
MAX_DOWNLOADS = 2


class ModelManager:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: LlamaClient) -> None:
        self.hass = hass
        self._entry = entry
        self._llama = client
        self.hub = HubClient(async_get_clientsession(hass))
        self._downloads: dict[str, dict[str, Any]] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._update_task: asyncio.Task | None = None
        self._update_error = ""

    # ---- where models live ---------------------------------------------------

    @property
    def models_dir(self) -> Path:
        # The app reads models from the shared folder. Without the Supervisor
        # there is no shared folder, so keep them next to the configuration.
        if is_hassio(self.hass):
            return Path("/share/warmind/models")
        return Path(self.hass.config.path("warmind_models"))

    @property
    def downloads_allowed(self) -> bool:
        return self._entry.options.get(CONF_ALLOW_DOWNLOADS, True)

    def _require_downloads(self) -> None:
        if not self.downloads_allowed:
            raise HubError("Model downloads are switched off in the Warmind Network options.")

    def _list_disk(self) -> dict:
        folder = self.models_dir
        files = []
        if folder.is_dir():
            for path in sorted(folder.iterdir()):
                if path.name.endswith(".gguf"):
                    files.append({"name": path.name, "size": path.stat().st_size, "partial": False})
                elif path.name.endswith(".gguf.part") and path.name[:-5] not in self._tasks:
                    files.append({"name": path.name[:-5], "size": path.stat().st_size, "partial": True})
        probe = folder
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        return {"files": files, "free": shutil.disk_usage(probe).free}

    # ---- Hugging Face ----------------------------------------------------------

    async def search(self, query: str) -> list[dict]:
        self._require_downloads()
        return await self.hub.search(query)

    async def files(self, repo: str) -> dict:
        self._require_downloads()
        return await self.hub.files(repo)

    async def start_download(self, repo: str, path: str) -> dict:
        self._require_downloads()
        file = await self.hub.find_file(repo, path)
        if file.name in self._tasks:
            raise HubError("That file is already downloading.")
        if len(self._tasks) >= MAX_DOWNLOADS:
            raise HubError("Two downloads are already running. Wait for one to finish.")
        disk = await self.hass.async_add_executor_job(self._list_disk)
        if disk["free"] < file.size + SPARE_BYTES:
            raise HubError("Not enough free disk space for that file.")

        state = {"name": file.name, "repo": repo, "total": file.size, "done": 0,
                 "state": "downloading", "error": ""}
        self._downloads[file.name] = state

        def on_progress(done: int) -> None:
            state["done"] = done

        async def run() -> None:
            try:
                await self.hub.download(
                    repo, file, self.models_dir, on_progress, self.hass.async_add_executor_job
                )
                state["state"] = "done"
            except asyncio.CancelledError:
                state["state"] = "cancelled"
                raise
            except HubError as err:
                state.update(state="error", error=str(err))
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Download of %s failed", file.name)
                state.update(state="error", error="The download failed. See the log.")
            finally:
                self._tasks.pop(file.name, None)

        self._tasks[file.name] = self.hass.async_create_background_task(
            run(), f"warmind download {file.name}"
        )
        return state

    def cancel(self, name: str) -> bool:
        task = self._tasks.get(name)
        if task is None:
            return False
        task.cancel()
        return True

    async def delete(self, name: str) -> None:
        """Delete a model file (and any half-finished download of it)."""
        name = safe_file_name(name)
        if name in self._tasks:
            raise HubError("Cancel the download first.")
        app = await self._find_app()
        if app and app["options"].get("model") == name and app["state"] == "started":
            raise HubError("That model is in use. Switch to another one first.")
        folder = self.models_dir

        def remove() -> None:
            (folder / name).unlink(missing_ok=True)
            (folder / f"{name}.part").unlink(missing_ok=True)

        await self.hass.async_add_executor_job(remove)
        self._downloads.pop(name, None)

    async def async_unload(self) -> None:
        if self._update_task is not None:
            # This only stops waiting for it; the Supervisor finishes the update.
            self._update_task.cancel()
        for task in list(self._tasks.values()):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    # ---- the llama-server app ----------------------------------------------------

    def _supervisor(self):
        from homeassistant.components.hassio import get_supervisor_client

        return get_supervisor_client(self.hass)

    async def _find_app(self) -> dict | None:
        """The installed Warmind llama-server app, or None."""
        if not is_hassio(self.hass):
            return None
        try:
            client = self._supervisor()
            for addon in await client.addons.list():
                if addon.slug.endswith(APP_SLUG_SUFFIX):
                    info = await client.addons.addon_info(addon.slug)
                    return {
                        "slug": addon.slug,
                        "state": str(getattr(info.state, "value", info.state)),
                        "options": dict(info.options or {}),
                        "version": str(getattr(info, "version", "") or ""),
                        "latest": str(getattr(info, "version_latest", "") or ""),
                        "update_available": bool(getattr(info, "update_available", False)),
                    }
        except Exception:  # noqa: BLE001 - the Supervisor being away must not break the panel
            _LOGGER.debug("Could not read app info from the Supervisor", exc_info=True)
        return None

    async def apply(self, rpc_servers: list[str], model: str) -> dict:
        """Save the GPU machine list and model choice, then (re)start the app."""
        try:
            servers = [clean_gpu_address(s) for s in rpc_servers if s.strip()]
        except ValueError as err:
            raise HubError(
                f"'{err}' is not a valid address. Use something like 192.168.1.21"
            ) from err
        if not servers:
            raise HubError("Add the address of at least one GPU machine.")
        if len(servers) > MAX_GPU_MACHINES:
            raise HubError("Too many GPU machines.")
        if model:
            model = safe_file_name(model)
            exists = await self.hass.async_add_executor_job((self.models_dir / model).is_file)
            if not exists:
                raise HubError(f"{model} has not been downloaded.")

        app = await self._find_app()
        if app is None:
            raise HubError(
                "The Warmind llama-server app is not installed, so this cannot be "
                "applied from here. Start llama-server yourself with: "
                f"--model {self.models_dir / model} --rpc {','.join(servers)}"
            )
        from aiohasupervisor.models import AddonsOptions

        client = self._supervisor()
        options = {**app["options"], "rpc_servers": servers, "model": model}
        await client.addons.set_addon_options(app["slug"], AddonsOptions(config=options))
        if app["state"] == "started":
            await client.addons.restart_addon(app["slug"])
        else:
            await client.addons.start_addon(app["slug"])
        return {"applied": True, "rpc_servers": servers, "model": model}

    async def stop(self) -> dict:
        """Stop the app. That unloads the model and frees the GPU machines' memory."""
        app = await self._require_app()
        if self.updating:
            raise HubError("The app is being updated. Wait for that to finish.")
        if app["state"] == "started":
            await self._supervisor().addons.stop_addon(app["slug"])
        return {"stopped": True}

    # ---- updating the app ----------------------------------------------------------

    async def _require_app(self) -> dict:
        app = await self._find_app()
        if app is None:
            raise HubError("The Warmind llama-server app is not installed.")
        return app

    @property
    def updating(self) -> bool:
        return self._update_task is not None and not self._update_task.done()

    async def check_updates(self) -> dict:
        """Ask the Supervisor to look for new app versions, then report."""
        await self._require_app()
        try:
            await self._supervisor().store.reload()
        except Exception as err:  # noqa: BLE001 - whatever went wrong, say it plainly
            _LOGGER.warning("Could not check for app updates: %s", err)
            raise HubError(
                "Could not check for updates. Home Assistant needs internet access for this."
            ) from err
        return await self.status()

    async def update_app(self) -> dict:
        """Update the app to its newest version.

        The Supervisor rebuilds the app, which takes minutes, so this starts
        the update and returns. ``status()`` says when it is done.
        """
        app = await self._require_app()
        if self.updating:
            raise HubError("The app is already being updated.")
        if not app["update_available"]:
            raise HubError("The app is already up to date.")
        from aiohasupervisor.models import StoreAddonUpdate

        client = self._supervisor()
        self._update_error = ""

        async def run() -> None:
            try:
                await client.store.update_addon(app["slug"], StoreAddonUpdate(backup=False))
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                _LOGGER.error("Updating the Warmind llama-server app failed: %s", err)
                self._update_error = (
                    "The app update failed. Try again from Settings → Apps → "
                    "Warmind llama-server; the Supervisor log says why."
                )

        self._update_task = self.hass.async_create_background_task(
            run(), "warmind app update"
        )
        return {"updating": True}

    # ---- everything the panel shows ------------------------------------------------

    async def status(self) -> dict:
        disk = await self.hass.async_add_executor_job(self._list_disk)
        app = await self._find_app()
        loading = False
        try:
            loaded = await asyncio.wait_for(self._llama.models(), timeout=4)
            reachable = True
        except LlamaLoadingError:
            loaded, reachable, loading = [], False, True
        except (LlamaError, TimeoutError):
            loaded, reachable = [], False
        return {
            "supervised": is_hassio(self.hass),
            "app": (
                {
                    "slug": app["slug"],  # the panel uses it to fetch the app's log
                    "state": app["state"],
                    "rpc_servers": list(app["options"].get("rpc_servers") or []),
                    "model": app["options"].get("model") or "",
                    "version": app["version"],
                    "latest": app["latest"],
                    "update_available": app["update_available"],
                    "updating": self.updating,
                    "update_error": self._update_error,
                }
                if app
                else None
            ),
            "server": {"reachable": reachable, "loading": loading, "models": loaded},
            "models_dir": str(self.models_dir),
            "files": disk["files"],
            "free": disk["free"],
            "downloads": list(self._downloads.values()),
            "downloads_allowed": self.downloads_allowed,
        }
