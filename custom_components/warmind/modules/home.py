"""home: look at and control the devices you have exposed to Assist.

This is the only module that calls Home Assistant services on devices. The
scheduler and presence modules both go through ``home__control``, so the
allowlist below is the complete list of things Warmind Network can ever do to a
device.
"""

from __future__ import annotations

from collections import defaultdict

import voluptuous as vol

from homeassistant.components.homeassistant.exposed_entities import async_should_expose
from homeassistant.core import State, valid_entity_id
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from ..const import CONF_GUARDED
from ..core import Module, PolicyEngine, Risk, ToolContext, ToolError, tool
from ..core.audit import redact

# domain -> the only actions the model may call on it.
ALLOWED_ACTIONS: dict[str, frozenset[str]] = {
    "light": frozenset({"turn_on", "turn_off", "toggle"}),
    "switch": frozenset({"turn_on", "turn_off", "toggle"}),
    "input_boolean": frozenset({"turn_on", "turn_off", "toggle"}),
    "fan": frozenset({"turn_on", "turn_off", "toggle", "set_percentage"}),
    "cover": frozenset({"open_cover", "close_cover", "stop_cover", "set_cover_position"}),
    "climate": frozenset({"set_temperature", "set_hvac_mode", "turn_on", "turn_off"}),
    "humidifier": frozenset({"turn_on", "turn_off", "set_humidity"}),
    "media_player": frozenset(
        {
            "turn_on",
            "turn_off",
            "media_play",
            "media_pause",
            "media_stop",
            "media_next_track",
            "media_previous_track",
            "volume_set",
            "volume_mute",
        }
    ),
    "vacuum": frozenset({"start", "pause", "return_to_base"}),
    "scene": frozenset({"turn_on"}),
    "script": frozenset({"turn_on"}),
    "input_number": frozenset({"set_value"}),
    "input_select": frozenset({"select_option"}),
    "button": frozenset({"press"}),
    "input_button": frozenset({"press"}),
    "lock": frozenset({"lock", "unlock"}),
    "alarm_control_panel": frozenset(
        {"alarm_arm_home", "alarm_arm_away", "alarm_arm_night", "alarm_disarm"}
    ),
}

# (domain, action) -> the only extra settings the model may send with it.
# Anything not listed takes no settings at all. Note what is deliberately
# missing: lock and alarm codes, script variables, and every way of naming a
# target. The model chooses *what* to do; only validated entity ids choose
# the target.
_LIGHT = frozenset(
    {"brightness", "brightness_pct", "brightness_step_pct", "color_temp_kelvin",
     "rgb_color", "hs_color", "color_name", "effect", "transition", "flash"}
)
ALLOWED_DATA: dict[tuple[str, str], frozenset[str]] = {
    ("light", "turn_on"): _LIGHT,
    ("light", "toggle"): _LIGHT,
    ("light", "turn_off"): frozenset({"transition"}),
    ("fan", "turn_on"): frozenset({"percentage", "preset_mode"}),
    ("fan", "set_percentage"): frozenset({"percentage"}),
    ("cover", "set_cover_position"): frozenset({"position"}),
    ("climate", "set_temperature"): frozenset(
        {"temperature", "target_temp_high", "target_temp_low", "hvac_mode"}
    ),
    ("climate", "set_hvac_mode"): frozenset({"hvac_mode"}),
    ("humidifier", "set_humidity"): frozenset({"humidity"}),
    ("media_player", "volume_set"): frozenset({"volume_level"}),
    ("media_player", "volume_mute"): frozenset({"is_volume_muted"}),
    ("scene", "turn_on"): frozenset({"transition"}),
    ("input_number", "set_value"): frozenset({"value"}),
    ("input_select", "select_option"): frozenset({"option"}),
}
MAX_SETTING_TEXT = 100
MAX_SETTING_LIST = 4

MAX_TARGETS = 20
MAX_LISTED = 100
MAX_IN_PROMPT = 150


class HomeModule(Module):
    id = "home"
    name = "Home control"
    description = "See and control devices that are exposed to Assist."

    # ---- helpers -----------------------------------------------------------

    def is_exposed(self, entity_id: str) -> bool:
        """May Warmind Network see this entity at all?

        Two ways in: the entity is exposed to Assist (Home Assistant's own
        setting), or it is on Warmind Network's "guarded devices" list. Put locks,
        alarms and garage doors on the guarded list and do NOT expose them to
        Assist: then Home Assistant's built-in voice commands cannot touch
        them, and Warmind Network only acts on them after a person approves.
        """
        if entity_id in self.runtime.entry.options.get(CONF_GUARDED, ()):
            return True
        return async_should_expose(self.hass, "conversation", entity_id)

    def _exposed_states(self) -> list[State]:
        return [s for s in self.hass.states.async_all() if self.is_exposed(s.entity_id)]

    def _area_name(self, entity_id: str) -> str | None:
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None:
            return None
        area_id = entry.area_id
        if area_id is None and entry.device_id:
            device = dr.async_get(self.hass).async_get(entry.device_id)
            area_id = device.area_id if device else None
        if area_id is None:
            return None
        area = ar.async_get(self.hass).async_get_area(area_id)
        return area.name if area else None

    def _get_exposed(self, entity_id: str) -> State:
        state = self.hass.states.get(entity_id) if valid_entity_id(entity_id) else None
        if state is None or not self.is_exposed(entity_id):
            # Same message either way, so the model cannot probe for hidden devices.
            raise ToolError(f"{entity_id} does not exist or is not exposed to Assist.")
        return state

    @staticmethod
    def _check_settings(domain: str, action: str, data: dict | None) -> None:
        """Refuse any extra setting that is not on the allowlist for this action."""
        if not data:
            return
        allowed = ALLOWED_DATA.get((domain, action), frozenset())
        unknown = sorted(str(key) for key in data if key not in allowed)
        if unknown:
            raise ToolError(
                f"{domain}.{action} does not accept: {', '.join(unknown)}. "
                + (f"Allowed settings: {', '.join(sorted(allowed))}." if allowed
                   else "It takes no settings.")
            )
        for key, value in data.items():
            simple = isinstance(value, (bool, int, float)) or (
                isinstance(value, str) and len(value) <= MAX_SETTING_TEXT
            )
            short_list = (
                isinstance(value, list)
                and len(value) <= MAX_SETTING_LIST
                and all(isinstance(v, (int, float)) for v in value)
            )
            if not (simple or short_list):
                raise ToolError(f"The value given for '{key}' is not usable.")

    def plan(self, entity_ids: list[str], action: str, data: dict | None = None) -> Risk:
        """Check an action without running it, and say how risky it is.

        Raises ToolError if any part of it is not allowed. The scheduler and
        presence modules use this to vet an action before storing it.
        """
        guarded = self.runtime.entry.options.get(CONF_GUARDED, ())
        if not entity_ids:
            raise ToolError("No entities given.")
        if len(entity_ids) > MAX_TARGETS:
            raise ToolError(f"At most {MAX_TARGETS} entities per call.")
        risk = Risk.CONTROL
        for entity_id in entity_ids:
            state = self._get_exposed(entity_id)
            allowed = ALLOWED_ACTIONS.get(state.domain)
            if allowed is None:
                raise ToolError(f"Warmind Network cannot control {state.domain} entities.")
            if action not in allowed:
                raise ToolError(
                    f"'{action}' is not allowed for {state.domain}. "
                    f"Allowed: {', '.join(sorted(allowed))}."
                )
            self._check_settings(state.domain, action, data)
            device_class = state.attributes.get("device_class")
            if entity_id in guarded:
                # You put it on the guarded list, so treat it as a way into the
                # house whatever it calls itself.
                if state.domain == "cover":
                    device_class = "garage"
                elif state.domain not in ("lock", "alarm_control_panel"):
                    # A guarded switch, script, button...: there is no telling
                    # which direction is the safe one, so every action is sensitive.
                    risk = max(risk, Risk.SENSITIVE)
            risk = max(risk, PolicyEngine.action_risk(state.domain, action, device_class))
        return risk

    def prompt(self) -> str | None:
        lines = []
        for state in sorted(self._exposed_states(), key=lambda s: s.entity_id):
            if state.domain not in ALLOWED_ACTIONS and state.domain not in (
                "sensor",
                "binary_sensor",
                "person",
                "weather",
            ):
                continue
            area = self._area_name(state.entity_id)
            lines.append(
                f"- {state.entity_id} | {state.name}"
                + (f" | {area}" if area else "")
            )
        if not lines:
            return "No devices are exposed to Assist yet."
        shown = lines[:MAX_IN_PROMPT]
        more = len(lines) - len(shown)
        return (
            "Devices (entity_id | name | area). Use home__get_state for values:\n"
            + "\n".join(shown)
            + (f"\n…and {more} more; use home__list_entities." if more else "")
        )

    # ---- tools -------------------------------------------------------------

    @tool(
        description="List exposed devices with their current state. Filter by "
        "domain (for example 'light') and/or area name.",
        parameters={vol.Optional("domain"): str, vol.Optional("area"): str},
        risk=Risk.READ,
    )
    async def list_entities(
        self, ctx: ToolContext, domain: str | None = None, area: str | None = None
    ) -> dict:
        found = []
        for state in self._exposed_states():
            if domain and state.domain != domain:
                continue
            area_name = self._area_name(state.entity_id)
            if area and (area_name or "").lower() != area.lower():
                continue
            found.append(
                {
                    "entity_id": state.entity_id,
                    "name": state.name,
                    "state": state.state,
                    "area": area_name,
                }
            )
        found.sort(key=lambda e: e["entity_id"])
        return {"entities": found[:MAX_LISTED], "total": len(found)}

    @tool(
        description="Get the current state and attributes of one device.",
        parameters={vol.Required("entity_id"): str},
        risk=Risk.READ,
    )
    async def get_state(self, ctx: ToolContext, entity_id: str) -> dict:
        state = self._get_exposed(entity_id)
        attributes = {
            key: value
            for key, value in state.attributes.items()
            if key != "entity_picture"
            and isinstance(value, (str, int, float, bool, list, type(None)))
        }
        return {
            "entity_id": entity_id,
            "name": state.name,
            "state": state.state,
            "area": self._area_name(entity_id),
            # redact() hides things like a camera's access_token.
            "attributes": redact(attributes),
            "last_changed": state.last_changed.isoformat(timespec="seconds"),
        }

    @tool(
        description="Control devices. 'action' is a Home Assistant service name "
        "for the device's domain, for example turn_on, turn_off, toggle, "
        "set_temperature, open_cover, close_cover, lock, media_pause. 'data' "
        "holds extra settings such as {\"brightness_pct\": 40} or "
        "{\"temperature\": 21}; only a fixed list of settings is accepted.",
        parameters={
            vol.Required("entity_ids"): [str],
            vol.Required("action"): str,
            vol.Optional("data"): dict,
        },
        risk=Risk.CONTROL,
    )
    async def control(
        self,
        ctx: ToolContext,
        entity_ids: list[str],
        action: str,
        data: dict | None = None,
    ) -> dict:
        risk = self.plan(entity_ids, action, data)
        names = [self.hass.states.get(e).name for e in entity_ids]
        # Unlocking, disarming and opening entry doors stop here unless a
        # person approves them.
        ctx.require(risk, f"{action.replace('_', ' ')}: {', '.join(names)}")

        extra = dict(data or {})  # already checked against ALLOWED_DATA by plan()
        by_domain: dict[str, list[str]] = defaultdict(list)
        for entity_id in entity_ids:
            by_domain[entity_id.split(".", 1)[0]].append(entity_id)
        try:
            for domain, ids in by_domain.items():
                await self.hass.services.async_call(
                    domain, action, {**extra, "entity_id": ids}, blocking=True
                )
        except (HomeAssistantError, vol.Invalid) as err:
            raise ToolError(f"Home Assistant refused: {err}") from err
        return {"success": True, "action": action, "entities": entity_ids}
