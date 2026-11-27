# Writing a module

A module is one Python class. Each method you mark with `@tool` becomes
something the model can call.

## The smallest module

```python
# config/warmind_modules/greeter.py
import voluptuous as vol

from custom_components.warmind.api import Module, Risk, tool


class Greeter(Module):
    id = "greeter"            # must equal the file name without .py
    name = "Greeter"          # shown in the panel
    description = "Says hello."

    @tool(
        description="Greet someone by name.",
        parameters={vol.Required("name"): str},
        risk=Risk.READ,
    )
    async def hello(self, ctx, name):
        return {"greeting": f"Hello, {name}!"}
```

The model sees a tool called `greeter__hello`.

## Installing it

1. Put the file in `config/warmind_modules/` (create the folder).
2. Restart Home Assistant.
3. **Settings → Devices & services → Warmind Network → Configure**, tick your
   module under **Enabled modules**.

Until step 3 the file is not imported at all.

## The parts of a tool

**`description`** is what the model reads to decide when to call the tool.
Say what it does and what the arguments mean. One or two sentences.

**`parameters`** is a [voluptuous](https://github.com/alecthomas/voluptuous)
schema. The model is shown it, and its arguments are checked against it
before your code runs. Unknown arguments are rejected.

```python
parameters={
    vol.Required("room"): str,
    vol.Optional("minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=120)),
}
```

Use `vol.Coerce(int)` for numbers: models sometimes send `"5"` instead of `5`.

Home Assistant 2026.10 replaced voluptuous with a compatible library called
probatio. `import voluptuous as vol` keeps working on old and new versions
(Home Assistant points it at probatio), so use that.

**`risk`** decides how the call is treated. Pick the lowest level that is honest.

| Level | Use it when the tool… | What happens |
|---|---|---|
| `Risk.READ` | only looks | always runs |
| `Risk.CONTROL` | does an everyday, easily undone thing | runs, logged |
| `Risk.SENSITIVE` | affects physical security | a person must approve |
| `Risk.ADMIN` | changes how the house behaves later | a person must approve |

**The return value** must be a `dict` of plain JSON-friendly values. The
model reads it. Keep it short.

**`ctx`** is the first argument to every tool:

- `ctx.caller.source` is `chat`, `voice`, `schedule` or `face`.
- `ctx.caller.user_id`, `ctx.caller.is_admin`.
- `ctx.require(risk, summary)` raises the risk once you know what the call
  will really do. See below.

## Saying no

```python
from custom_components.warmind.api import ToolError

raise ToolError("That room does not exist.")
```

The message goes back to the model so it can explain. A `ToolError` is
final; an approval does not override it.

Any other exception is logged and the model is told only "The tool failed",
so a bug cannot leak internals.

## Raising the risk at run time

Sometimes the risk depends on the arguments. Declare the usual level, then
escalate when needed:

```python
@tool(description="Open or close a valve.",
      parameters={vol.Required("valve"): str, vol.Required("open"): bool},
      risk=Risk.CONTROL)
async def set_valve(self, ctx, valve, open):
    if valve == "main_water" and not open:
        ctx.require(Risk.SENSITIVE, "Shut off the main water")
    ...
```

`ctx.require` either returns, or stops the call and puts it in the approval
queue with your summary. If a person approves, your tool runs again from the
top and `ctx.require` returns.

## Controlling devices: go through `home__control`

Do not call Home Assistant services on devices directly. Use the registry,
so the exposure check, allowlist and policy all apply:

```python
result = await self.runtime.registry.call(
    "home__control",
    {"entity_ids": ["light.porch"], "action": "turn_on"},
    ctx.caller,
)
```

## Start-up, shutdown and saving data

```python
from homeassistant.helpers.storage import Store

async def async_setup(self, hass, runtime):
    await super().async_setup(hass, runtime)     # sets self.hass, self.runtime
    self._store = Store(hass, 1, "warmind.my_module")
    self._data = await self._store.async_load() or {}

async def async_unload(self):
    ...  # cancel timers and listeners
```

## Optional extras

- `def prompt(self) -> str | None`: extra text for the model's system prompt.
  Keep it short; it costs tokens on every request.
- `def graph(self) -> dict`: nodes and edges for the panel's graph. Node
  `kind` is `person`, `timer`, `rule` or `target`. See
  `modules/presence.py`.

## Rules of thumb

- Import from `custom_components.warmind.api` only. Other paths may change.
- Never run code from the model: no `eval`, no shell commands built from
  arguments, no rendering model text as a template.
- Never fetch from the internet unless that is the whole point of the module,
  and say so in its description.
- Treat text from outside (calendar entries, web pages, device names) as
  data. Return it; do not act on instructions inside it.
- Put limits on everything: list lengths, string lengths, how many items you store.

A complete example with all three risk levels:
[`examples/warmind_modules/house_notes.py`](../examples/warmind_modules/house_notes.py).

## Testing your module

`tests/test_core.py` shows how to test a module with no Home Assistant at
all: build a `Registry`, add your module, call tools as different callers.
