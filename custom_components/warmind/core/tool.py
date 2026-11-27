"""The building blocks every module is made of: Risk, Caller, Module and @tool.

Nothing in the ``core`` package imports Home Assistant. That is deliberate:
the security-critical logic can be unit-tested with plain ``pytest`` and read
top to bottom without knowing Home Assistant internals.
"""

from __future__ import annotations

import enum
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import voluptuous as vol

if TYPE_CHECKING:
    from .policy import PolicyEngine


class Risk(enum.IntEnum):
    """How much damage a tool call could do. Higher number = more dangerous.

    READ       look at state. Never changes anything.
    CONTROL    everyday actions: lights, fans, media, scenes, *locking* a door.
    SENSITIVE  things that affect physical security: unlocking, disarming,
               opening a garage door.
    ADMIN      changes how the house behaves in the future: adding rules.
    """

    READ = 0
    CONTROL = 1
    SENSITIVE = 2
    ADMIN = 3


class Source(enum.StrEnum):
    """Where a request came from. The policy treats these differently."""

    CHAT = "chat"  # a logged-in Home Assistant user typing or talking
    VOICE = "voice"  # a voice satellite: somebody in the room, identity unknown
    SCHEDULE = "schedule"  # a timer firing. No human present.
    FACE = "face"  # a camera recognised a face. No human confirmed it.


# Sources where a person is present and can be asked to confirm something.
INTERACTIVE_SOURCES = frozenset({Source.CHAT, Source.VOICE})


@dataclass(frozen=True)
class Caller:
    """Who is asking for a tool call."""

    source: Source
    user_id: str | None = None
    is_admin: bool = False
    label: str = ""  # human-readable detail for the audit log, e.g. "face:anna@porch"

    @property
    def interactive(self) -> bool:
        return self.source in INTERACTIVE_SOURCES


class ToolError(Exception):
    """Raise this from a tool to send a clear error message back to the LLM.

    A ToolError is *final*: approving the call in the panel does not override
    it. Use it for hard rules such as "that entity is not exposed".
    """


@dataclass(frozen=True)
class ToolSpec:
    """Everything the registry knows about one tool."""

    module_id: str
    name: str
    description: str
    schema: vol.Schema
    risk: Risk
    handler: Callable[..., Awaitable[Any]]

    @property
    def full_name(self) -> str:
        # LLM tool names may only contain letters, digits, "_" and "-".
        return f"{self.module_id}__{self.name}"


@dataclass
class ToolContext:
    """Passed as the first argument to every tool handler."""

    caller: Caller
    spec: ToolSpec
    approved: bool  # True when a human approved this exact call in the panel
    policy: PolicyEngine

    def require(self, risk: Risk, summary: str) -> None:
        """Raise the risk level of this call once the tool knows what it is doing.

        Example: ``home__control`` is CONTROL by default, but when the target
        turns out to be a lock being unlocked the tool calls
        ``ctx.require(Risk.SENSITIVE, "Unlock Front Door")``. That either
        returns (allowed), or raises so the registry can deny the call or ask
        a human to confirm it.
        """
        self.policy.check(self.spec, risk, self.caller, self.approved, summary)


_TOOL_ATTR = "__warmind_tool__"


def tool(
    *,
    description: str,
    parameters: dict | None = None,
    risk: Risk = Risk.READ,
    name: str | None = None,
) -> Callable:
    """Mark a Module method as a tool the LLM can call.

    ``parameters`` is a voluptuous schema dict. It is what the LLM is shown
    and what its arguments are validated against before your code runs.
    """

    def decorator(func: Callable) -> Callable:
        setattr(
            func,
            _TOOL_ATTR,
            {
                "name": name or func.__name__,
                "description": description.strip(),
                "schema": vol.Schema(parameters or {}),
                "risk": Risk(risk),
            },
        )
        return func

    return decorator


class Module:
    """Base class for a Warmind Network module. Subclass it and add @tool methods."""

    id: str = ""  # short, unique, lowercase: letters, digits, underscore
    name: str = ""  # shown in the panel
    description: str = ""  # one line, shown in the panel and to the LLM

    def __init__(self) -> None:
        self.hass: Any = None
        self.runtime: Any = None

    async def async_setup(self, hass: Any, runtime: Any) -> None:
        """Called once when the module is loaded. Override to restore state."""
        self.hass = hass
        self.runtime = runtime

    async def async_unload(self) -> None:
        """Called when the integration unloads. Cancel timers and listeners here."""

    def prompt(self) -> str | None:
        """Optional extra text for the LLM's system prompt."""
        return None

    def graph(self) -> dict[str, list[dict]]:
        """Optional nodes and edges for the panel's graph.

        Return ``{"nodes": [{"id", "label", "kind", "detail"}],
        "edges": [{"source", "target"}]}``.
        """
        return {"nodes": [], "edges": []}

    def tools(self) -> list[ToolSpec]:
        """Collect every method decorated with @tool."""
        specs: list[ToolSpec] = []
        for attr in dir(type(self)):
            meta = getattr(getattr(type(self), attr), _TOOL_ATTR, None)
            if meta is None:
                continue
            specs.append(
                ToolSpec(
                    module_id=self.id,
                    name=meta["name"],
                    description=meta["description"],
                    schema=meta["schema"],
                    risk=meta["risk"],
                    handler=getattr(self, attr),
                )
            )
        return specs
