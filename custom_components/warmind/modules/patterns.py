"""patterns: spot habits in your history ("the hall light goes on about 06:40").

Read-only. It reads Home Assistant's recorder database and reports what it
finds; it never creates automations on its own. The maths lives in
``core/habits.py``.
"""

from __future__ import annotations

from datetime import timedelta
from functools import partial

import voluptuous as vol

from homeassistant.util import dt as dt_util

from ..core import Module, Risk, ToolContext, ToolError, tool
from ..core.habits import find_habits

WATCHED_DOMAINS = ("light", "switch", "fan", "cover", "media_player", "climate")
MAX_ENTITIES = 40
IGNORED_STATES = ("unavailable", "unknown")


class PatternsModule(Module):
    id = "patterns"
    name = "Patterns"
    description = "Find daily habits in device history."

    @tool(
        description="Look at the last N days of history and report things that "
        "happen at about the same time most days. Use it to suggest routines.",
        parameters={
            vol.Optional("days"): vol.All(vol.Coerce(int), vol.Range(min=5, max=30)),
        },
        risk=Risk.READ,
    )
    async def suggest_routines(self, ctx: ToolContext, days: int = 14) -> dict:
        if "recorder" not in self.hass.config.components:
            raise ToolError("The recorder integration is not running.")
        from homeassistant.components.recorder import get_instance, history

        home = self.runtime.registry.module("home")
        if home is None:
            raise ToolError("The home module is not available.")
        entity_ids = [
            s.entity_id
            for s in self.hass.states.async_all(WATCHED_DOMAINS)
            if home.is_exposed(s.entity_id)
        ][:MAX_ENTITIES]

        end = dt_util.utcnow()
        start = end - timedelta(days=days)
        recorder = get_instance(self.hass)
        changes = []
        for entity_id in entity_ids:
            result = await recorder.async_add_executor_job(
                partial(
                    history.state_changes_during_period,
                    self.hass,
                    start,
                    end,
                    entity_id,
                    no_attributes=True,
                    include_start_time_state=False,
                )
            )
            for state in result.get(entity_id, []):
                if state.state not in IGNORED_STATES:
                    changes.append(
                        (entity_id, state.state, dt_util.as_local(state.last_changed))
                    )

        habits = find_habits(changes, days)
        for habit in habits:
            state = self.hass.states.get(habit["entity_id"])
            habit["name"] = state.name if state else habit["entity_id"]
        return {"days_analysed": days, "entities_checked": len(entity_ids), "habits": habits[:25]}
