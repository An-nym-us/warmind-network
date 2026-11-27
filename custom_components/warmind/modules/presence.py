"""presence: "when the porch camera sees Anna, turn on the hallway lights".

Warmind Network does not do face recognition itself. Something else on your
network does (Frigate, for example) and tells Warmind Network through the
``warmind.report_face`` service. See docs/FACE_RECOGNITION.md.

A face is NOT a key. A photo can fool a camera. So anything a face triggers
runs as the FACE source, and the policy refuses security-sensitive actions
from that source. A face can turn the lights on; it can never unlock a door.
"""

from __future__ import annotations

import secrets
from collections import deque
from datetime import datetime, timedelta

import voluptuous as vol

from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from ..const import EVENT_PERSON_SEEN
from ..core import Caller, Module, Risk, Source, ToolContext, ToolError, tool

MAX_RULES = 50
DEFAULT_CONFIDENCE = 0.85
DEFAULT_COOLDOWN_MINUTES = 10

_ACTION_SCHEMA = {
    vol.Required("entity_ids"): [str],
    vol.Required("action"): str,
    vol.Optional("data"): dict,
}


class PresenceModule(Module):
    id = "presence"
    name = "Presence"
    description = "Run actions when a camera recognises someone arriving."

    def __init__(self) -> None:
        super().__init__()
        self._rules: dict[str, dict] = {}
        self._last_fired: dict[str, datetime] = {}
        self._sightings: deque[dict] = deque(maxlen=50)
        self._store: Store | None = None

    async def async_setup(self, hass, runtime) -> None:
        await super().async_setup(hass, runtime)
        self._store = Store(hass, 1, "warmind.presence")
        self._rules = {r["id"]: r for r in await self._store.async_load() or []}

    async def _save(self) -> None:
        await self._store.async_save(list(self._rules.values()))

    # ---- called by the warmind.report_face service ----------------------

    async def async_report_face(self, name: str, camera: str, confidence: float) -> None:
        name, camera = name.strip().lower(), camera.strip().lower()
        now = dt_util.utcnow()
        sighting = {
            "person": name,
            "camera": camera,
            "confidence": round(confidence, 2),
            "time": now.isoformat(timespec="seconds"),
        }
        self._sightings.appendleft(sighting)
        self.hass.bus.async_fire(EVENT_PERSON_SEEN, sighting)
        if not self.runtime.registry.is_enabled(self.id):
            return

        for rule in list(self._rules.values()):
            if not self._matches(rule, name, camera, confidence, now):
                continue
            self._last_fired[rule["id"]] = now
            caller = Caller(source=Source.FACE, label=f"face:{name}@{camera or 'any'}")
            for action in rule["actions"]:
                await self.runtime.registry.call("home__control", action, caller)

    def _matches(
        self, rule: dict, name: str, camera: str, confidence: float, now: datetime
    ) -> bool:
        if rule["person"] != name or confidence < rule["min_confidence"]:
            return False
        if rule["camera"] and rule["camera"] != camera:
            return False
        last = self._last_fired.get(rule["id"])
        if last and now - last < timedelta(minutes=rule["cooldown_minutes"]):
            return False
        if rule["must_be_home_entity"]:
            # Optional second factor: their phone must also be home.
            state = self.hass.states.get(rule["must_be_home_entity"])
            if state is None or state.state != "home":
                return False
        return True

    def graph(self) -> dict:
        nodes, edges = [], []
        for rule in self._rules.values():
            person, rule_id = f"person:{rule['person']}", f"rule:{rule['id']}"
            where = rule["camera"] or "any camera"
            nodes.append(
                {"id": person, "label": rule["person"].title(), "kind": "person",
                 "detail": "Recognised face"}
            )
            nodes.append(
                {"id": rule_id, "label": f"seen on {where}", "kind": "rule",
                 "detail": f"Match ≥ {int(rule['min_confidence'] * 100)}%, "
                 f"at most once per {rule['cooldown_minutes']} min"
                 + (f", and {rule['must_be_home_entity']} is home"
                    if rule["must_be_home_entity"] else "")}
            )
            edges.append({"source": person, "target": rule_id})
            for action in rule["actions"]:
                for entity_id in action["entity_ids"]:
                    state = self.hass.states.get(entity_id)
                    nodes.append(
                        {"id": f"target:{entity_id}",
                         "label": state.name if state else entity_id,
                         "kind": "target", "detail": entity_id}
                    )
                    edges.append(
                        {"source": rule_id, "target": f"target:{entity_id}",
                         "label": action["action"].replace("_", " ")}
                    )
        return {"nodes": nodes, "edges": edges}

    # ---- tools -------------------------------------------------------------

    @tool(description="Who is home right now, from Home Assistant person entities.",
          risk=Risk.READ)
    async def who_is_home(self, ctx: ToolContext) -> dict:
        home = self.runtime.registry.module("home")
        people = [
            {"name": s.name, "state": s.state}
            for s in self.hass.states.async_all("person")
            if home is None or home.is_exposed(s.entity_id)
        ]
        return {"people": people}

    @tool(description="Recent face sightings reported by the cameras.", risk=Risk.READ)
    async def recent_sightings(self, ctx: ToolContext) -> dict:
        return {"sightings": list(self._sightings)[:20]}

    @tool(description="List the arrival rules.", risk=Risk.READ)
    async def list_arrival_rules(self, ctx: ToolContext) -> dict:
        return {"rules": list(self._rules.values())}

    @tool(
        description="Create a rule: when a camera recognises 'person', run the "
        "actions (same shape as home__control). Needs an administrator's "
        "approval. Security-sensitive actions are not allowed in rules.",
        parameters={
            vol.Required("person"): vol.All(str, vol.Length(min=1, max=64)),
            vol.Required("actions"): vol.All([_ACTION_SCHEMA], vol.Length(min=1, max=10)),
            vol.Optional("camera"): str,
            vol.Optional("min_confidence"): vol.All(
                vol.Coerce(float), vol.Range(min=0.5, max=1.0)
            ),
            vol.Optional("must_be_home_entity"): str,
            vol.Optional("cooldown_minutes"): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=1440)
            ),
        },
        risk=Risk.ADMIN,
    )
    async def add_arrival_rule(
        self,
        ctx: ToolContext,
        person: str,
        actions: list[dict],
        camera: str = "",
        min_confidence: float = DEFAULT_CONFIDENCE,
        must_be_home_entity: str = "",
        cooldown_minutes: int = DEFAULT_COOLDOWN_MINUTES,
    ) -> dict:
        home = self.runtime.registry.module("home")
        if home is None:
            raise ToolError("The home module is not available.")
        if len(self._rules) >= MAX_RULES:
            raise ToolError("Too many rules. Remove some first.")
        for action in actions:
            if home.plan(action["entity_ids"], action["action"], action.get("data")) > Risk.CONTROL:
                raise ToolError(
                    "A face is not a key: rules cannot unlock, disarm or open "
                    "entry doors."
                )
        if must_be_home_entity:
            domain = must_be_home_entity.split(".", 1)[0]
            if domain not in ("person", "device_tracker") or (
                self.hass.states.get(must_be_home_entity) is None
            ):
                raise ToolError("must_be_home_entity must be an existing person or device_tracker.")
        rule = {
            "id": secrets.token_hex(3),
            "person": person.strip().lower(),
            "camera": camera.strip().lower(),
            "min_confidence": min_confidence,
            "must_be_home_entity": must_be_home_entity,
            "cooldown_minutes": cooldown_minutes,
            "actions": [
                {"entity_ids": a["entity_ids"], "action": a["action"], "data": a.get("data", {})}
                for a in actions
            ],
        }
        self._rules[rule["id"]] = rule
        await self._save()
        return {"created": True, "rule": rule}

    @tool(
        description="Delete an arrival rule by its id. Needs an administrator's approval.",
        parameters={vol.Required("rule_id"): str},
        risk=Risk.ADMIN,
    )
    async def remove_arrival_rule(self, ctx: ToolContext, rule_id: str) -> dict:
        if rule_id not in self._rules:
            raise ToolError(f"No rule with id {rule_id}.")
        del self._rules[rule_id]
        await self._save()
        return {"removed": True, "rule_id": rule_id}
