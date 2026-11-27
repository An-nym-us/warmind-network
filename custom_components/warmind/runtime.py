"""The objects shared by every part of the integration while it is loaded."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN
from .core import AuditLog, Registry
from .core.llama_client import LlamaClient
from .model_manager import ModelManager


@dataclass
class Runtime:
    hass: HomeAssistant
    entry: ConfigEntry
    client: LlamaClient
    registry: Registry
    audit: AuditLog
    models: ModelManager


@callback
def get_runtime(hass: HomeAssistant) -> Runtime | None:
    """The running Warmind Network instance, or None if it is not set up."""
    return hass.data.get(DOMAIN)
