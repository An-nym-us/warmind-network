"""scheduler: "turn the porch light off in 20 minutes".

A job is stored on disk and survives a restart. When it fires it calls
``home__control`` through the registry as the SCHEDULE source, so the policy
is checked again at that moment. Security-sensitive actions cannot be
scheduled at all, because nobody would be there to approve them.
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta

import voluptuous as vol

from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from ..const import EVENT_SCHEDULE_RAN
from ..core import Caller, Module, Risk, Source, ToolContext, ToolError, tool

MAX_JOBS = 50
MAX_AHEAD = timedelta(days=7)


class SchedulerModule(Module):
    id = "scheduler"
    name = "Scheduler"
    description = "Run a device action later, once."

    def __init__(self) -> None:
        super().__init__()
        self._jobs: dict[str, dict] = {}
        self._timers: dict[str, CALLBACK_TYPE] = {}
        self._store: Store | None = None

    async def async_setup(self, hass, runtime) -> None:
        await super().async_setup(hass, runtime)
        self._store = Store(hass, 1, "warmind.scheduler")
        now = dt_util.utcnow()
        for job in await self._store.async_load() or []:
            when = dt_util.parse_datetime(job["when"])
            # A job that came due while Home Assistant was off is dropped, not
            # run late: a light turning on hours after you asked is a surprise.
            if when is not None and when > now:
                self._jobs[job["id"]] = job
                self._arm(job["id"], when)
        await self._save()

    async def async_unload(self) -> None:
        for cancel in self._timers.values():
            cancel()
        self._timers.clear()

    async def _save(self) -> None:
        await self._store.async_save(list(self._jobs.values()))

    def _arm(self, job_id: str, when: datetime) -> None:
        @callback
        def fire(_now: datetime) -> None:
            self.hass.async_create_task(self._run(job_id))

        self._timers[job_id] = async_track_point_in_utc_time(self.hass, fire, when)

    async def _run(self, job_id: str) -> None:
        self._timers.pop(job_id, None)
        job = self._jobs.pop(job_id, None)
        if job is None:
            return
        await self._save()
        result = await self.runtime.registry.call(
            "home__control",
            {"entity_ids": job["entity_ids"], "action": job["action"], "data": job["data"]},
            Caller(source=Source.SCHEDULE, label=f"job:{job_id}"),
        )
        self.hass.bus.async_fire(EVENT_SCHEDULE_RAN, {"job": job, "result": result})

    def _resolve_time(self, delay_seconds: int | None, at: str | None) -> datetime:
        if (delay_seconds is None) == (at is None):
            raise ToolError("Give exactly one of delay_seconds or at.")
        now = dt_util.utcnow()
        if delay_seconds is not None:
            when = now + timedelta(seconds=delay_seconds)
        else:
            local_now = dt_util.now()
            if (parsed := dt_util.parse_datetime(at)) is not None:
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=local_now.tzinfo)
            elif (time_only := dt_util.parse_time(at)) is not None:
                parsed = local_now.replace(
                    hour=time_only.hour, minute=time_only.minute, second=0, microsecond=0
                )
                if parsed <= local_now:
                    parsed += timedelta(days=1)
            else:
                raise ToolError("Could not read 'at'. Use HH:MM or YYYY-MM-DDTHH:MM.")
            when = dt_util.as_utc(parsed)
        if when <= now:
            raise ToolError("That time is in the past.")
        if when - now > MAX_AHEAD:
            raise ToolError("Jobs can be at most 7 days ahead.")
        return when

    def graph(self) -> dict:
        nodes, edges = [], []
        for job in self._jobs.values():
            when = dt_util.as_local(dt_util.parse_datetime(job["when"]))
            trigger, rule = f"timer:{job['id']}", f"job:{job['id']}"
            nodes.append(
                {"id": trigger, "label": when.strftime("%a %H:%M"), "kind": "timer",
                 "detail": "One-off timer"}
            )
            nodes.append(
                {"id": rule, "label": job["action"].replace("_", " "), "kind": "rule",
                 "detail": f"Scheduled job {job['id']}"}
            )
            edges.append({"source": trigger, "target": rule})
            for entity_id in job["entity_ids"]:
                state = self.hass.states.get(entity_id)
                nodes.append(
                    {"id": f"target:{entity_id}", "label": state.name if state else entity_id,
                     "kind": "target", "detail": entity_id}
                )
                edges.append({"source": rule, "target": f"target:{entity_id}"})
        return {"nodes": nodes, "edges": edges}

    # ---- tools -------------------------------------------------------------

    @tool(
        description="Run a device action once, later. Same entity_ids/action/data "
        "as home__control. Give either delay_seconds, or 'at' as HH:MM (next "
        "time it is that o'clock) or YYYY-MM-DDTHH:MM in local time.",
        parameters={
            vol.Required("entity_ids"): [str],
            vol.Required("action"): str,
            vol.Optional("data"): dict,
            vol.Optional("delay_seconds"): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=7 * 86400)
            ),
            vol.Optional("at"): str,
        },
        risk=Risk.CONTROL,
    )
    async def schedule_action(
        self,
        ctx: ToolContext,
        entity_ids: list[str],
        action: str,
        data: dict | None = None,
        delay_seconds: int | None = None,
        at: str | None = None,
    ) -> dict:
        home = self.runtime.registry.module("home")
        if home is None or not self.runtime.registry.is_enabled("home"):
            raise ToolError("The home module is disabled, so nothing can be scheduled.")
        if home.plan(entity_ids, action, data) > Risk.CONTROL:
            raise ToolError(
                "Security-sensitive actions (unlock, disarm, open an entry door) "
                "cannot be scheduled."
            )
        if len(self._jobs) >= MAX_JOBS:
            raise ToolError("Too many scheduled jobs. Cancel some first.")
        when = self._resolve_time(delay_seconds, at)
        job = {
            "id": secrets.token_hex(3),
            "when": when.isoformat(),
            "entity_ids": entity_ids,
            "action": action,
            "data": data or {},
        }
        self._jobs[job["id"]] = job
        self._arm(job["id"], when)
        await self._save()
        return {
            "scheduled": True,
            "job_id": job["id"],
            "runs_at": dt_util.as_local(when).strftime("%Y-%m-%d %H:%M"),
        }

    @tool(description="List the jobs waiting to run.", risk=Risk.READ)
    async def list_scheduled(self, ctx: ToolContext) -> dict:
        return {
            "jobs": [
                {
                    "job_id": job["id"],
                    "runs_at": dt_util.as_local(
                        dt_util.parse_datetime(job["when"])
                    ).strftime("%Y-%m-%d %H:%M"),
                    "action": job["action"],
                    "entity_ids": job["entity_ids"],
                }
                for job in sorted(self._jobs.values(), key=lambda j: j["when"])
            ]
        }

    @tool(
        description="Cancel a scheduled job by its job_id.",
        parameters={vol.Required("job_id"): str},
        risk=Risk.CONTROL,
    )
    async def cancel_scheduled(self, ctx: ToolContext, job_id: str) -> dict:
        if job_id not in self._jobs:
            raise ToolError(f"No job with id {job_id}.")
        del self._jobs[job_id]
        if cancel := self._timers.pop(job_id, None):
            cancel()
        await self._save()
        return {"cancelled": True, "job_id": job_id}
