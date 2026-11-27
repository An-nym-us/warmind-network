"""house_notes: an example module you can copy.

To install it, copy this file to <config>/warmind_modules/house_notes.py,
restart Home Assistant, then tick "house_notes" under
Settings > Devices & services > Warmind Network > Configure > Enabled modules.

Rules for a module file:
  * the file name, minus ".py", must equal the module's ``id``
  * import only from ``custom_components.warmind.api``
"""

import voluptuous as vol

from homeassistant.helpers.storage import Store

from custom_components.warmind.api import Module, Risk, ToolContext, ToolError, tool

MAX_NOTES = 100


class HouseNotes(Module):
    id = "house_notes"
    name = "House notes"
    description = "Remember short notes about the house and recall them later."

    async def async_setup(self, hass, runtime) -> None:
        """Runs once at start-up. Load anything you saved earlier."""
        await super().async_setup(hass, runtime)
        self._store = Store(hass, 1, "warmind.house_notes")
        self._notes: list[str] = await self._store.async_load() or []

    # READ: only looks. Always allowed.
    @tool(description="List the notes saved about the house.", risk=Risk.READ)
    async def list_notes(self, ctx: ToolContext) -> dict:
        return {"notes": self._notes}

    # CONTROL: changes something small. Allowed, and written to the audit log.
    @tool(
        description="Save a short note about the house, e.g. 'bins go out on Tuesday'.",
        parameters={vol.Required("text"): vol.All(str, vol.Length(min=1, max=200))},
        risk=Risk.CONTROL,
    )
    async def add_note(self, ctx: ToolContext, text: str) -> dict:
        if len(self._notes) >= MAX_NOTES:
            # ToolError sends a clear message back to the model.
            raise ToolError("The notebook is full. Clear it first.")
        self._notes.append(text)
        await self._store.async_save(self._notes)
        return {"saved": True, "count": len(self._notes)}

    # ADMIN: a person must approve this in the Warmind Network panel.
    @tool(description="Delete every note.", risk=Risk.ADMIN)
    async def clear_notes(self, ctx: ToolContext) -> dict:
        self._notes = []
        await self._store.async_save(self._notes)
        return {"cleared": True}
