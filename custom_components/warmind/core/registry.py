"""The registry: holds every module's tools and is the only way to run one.

Every call, whether it comes from the LLM, a timer or a face trigger, goes
through ``Registry.call``. That gives one choke point for validation, policy,
confirmation and the audit log.
"""

from __future__ import annotations

import logging
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import voluptuous as vol

from .audit import AuditLog
from .policy import ConfirmationRequired, PolicyDenied, PolicyEngine
from .tool import Caller, Module, Risk, ToolContext, ToolError, ToolSpec

_LOGGER = logging.getLogger(__name__)

_VALID_ID = re.compile(r"^[a-z][a-z0-9_]{0,30}$")
MAX_PENDING = 10


@dataclass
class PendingAction:
    """A call that is waiting for a human to approve it."""

    id: str
    tool: str
    args: dict
    caller: Caller
    summary: str
    risk: Risk
    expires: float  # monotonic clock

    def as_dict(self, now: float) -> dict:
        return {
            "id": self.id,
            "tool": self.tool,
            "args": self.args,
            "source": str(self.caller.source),
            "summary": self.summary,
            "risk": self.risk.name.lower(),
            "expires_in": max(0, int(self.expires - now)),
        }


class Registry:
    def __init__(
        self,
        policy: PolicyEngine,
        audit: AuditLog,
        *,
        confirmation_ttl: float = 120,
        on_pending: Callable[[PendingAction], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.policy = policy
        self.audit = audit
        self._ttl = confirmation_ttl
        self._on_pending = on_pending
        self._clock = clock
        self._modules: dict[str, Module] = {}
        self._tools: dict[str, ToolSpec] = {}
        self._pending: dict[str, PendingAction] = {}

    # ---- modules -----------------------------------------------------------

    def add_module(self, module: Module) -> None:
        if not _VALID_ID.match(module.id):
            raise ValueError(f"Invalid module id {module.id!r}")
        if module.id in self._modules:
            raise ValueError(f"Module id {module.id!r} is already registered")
        specs = module.tools()
        for spec in specs:
            if not _VALID_ID.match(spec.name):
                raise ValueError(f"Invalid tool name {spec.name!r} in {module.id}")
        self._modules[module.id] = module
        for spec in specs:
            self._tools[spec.full_name] = spec

    def module(self, module_id: str) -> Module | None:
        return self._modules.get(module_id)

    @property
    def modules(self) -> list[Module]:
        return list(self._modules.values())

    def is_enabled(self, module_id: str) -> bool:
        return module_id in self.policy.settings.enabled_modules

    def enabled_tools(self) -> list[ToolSpec]:
        """The tools the LLM is told about."""
        return [s for s in self._tools.values() if self.is_enabled(s.module_id)]

    # ---- calling -----------------------------------------------------------

    async def call(
        self,
        tool_name: str,
        args: dict,
        caller: Caller,
        *,
        _approved: bool = False,
    ) -> dict:
        """Run a tool. Always returns a JSON-friendly dict, never raises.

        Errors come back as ``{"error": ..., "message": ...}`` so the LLM can
        read them and explain to the person what happened.
        """
        started = self._clock()
        args = dict(args or {})

        def done(outcome: str, detail: str = "") -> None:
            self.audit.record(
                tool=tool_name,
                args=args,
                caller=caller,
                outcome=outcome,
                detail=detail,
                duration_ms=int((self._clock() - started) * 1000),
            )

        spec = self._tools.get(tool_name)
        if spec is None:
            done("denied", "unknown tool")
            return {"error": "unknown_tool", "message": f"No tool named {tool_name}."}

        try:
            self.policy.throttle(caller)
            clean = spec.schema(args)
            self.policy.check(
                spec, spec.risk, caller, _approved, f"Run {spec.full_name}"
            )
            ctx = ToolContext(
                caller=caller, spec=spec, approved=_approved, policy=self.policy
            )
            result = await spec.handler(ctx, **clean)
        except vol.Invalid as err:
            done("invalid", str(err))
            return {"error": "invalid_arguments", "message": str(err)}
        except PolicyDenied as err:
            done("denied", str(err))
            return {"error": "denied", "message": str(err)}
        except ConfirmationRequired as err:
            return self._ask_human(spec, args, caller, err, done)
        except ToolError as err:
            done("error", str(err))
            return {"error": "tool_error", "message": str(err)}
        except Exception:  # noqa: BLE001 - a module bug must not crash the agent
            _LOGGER.exception("Tool %s crashed", tool_name)
            done("error", "internal error")
            return {"error": "internal_error", "message": "The tool failed."}

        done("approved" if _approved else "allowed")
        return result if isinstance(result, dict) else {"result": result}

    # ---- human confirmation -----------------------------------------------

    def _ask_human(
        self,
        spec: ToolSpec,
        args: dict,
        caller: Caller,
        request: ConfirmationRequired,
        done: Callable[[str, str], None],
    ) -> dict:
        self._drop_expired()
        # Asking twice for the same thing reuses the first request.
        pending = next(
            (
                p
                for p in self._pending.values()
                if p.tool == spec.full_name and p.args == args
            ),
            None,
        )
        if pending is None:
            if len(self._pending) >= MAX_PENDING:
                done("denied", "too many pending confirmations")
                return {
                    "error": "denied",
                    "message": "Too many actions are already waiting for approval.",
                }
            pending = PendingAction(
                id=secrets.token_urlsafe(9),
                tool=spec.full_name,
                args=args,
                caller=caller,
                summary=request.summary,
                risk=request.risk,
                expires=self._clock() + self._ttl,
            )
            self._pending[pending.id] = pending
            if self._on_pending is not None:
                self._on_pending(pending)
        done("needs_confirmation", request.summary)
        # The pending id is deliberately NOT returned: the model must not be
        # able to approve its own request.
        return {
            "status": "needs_confirmation",
            "message": (
                f"'{request.summary}' has NOT been done. An administrator must "
                "approve it in the Warmind Network panel within "
                f"{int(self._ttl)} seconds. Tell the person this."
            ),
        }

    def pending(self) -> list[dict]:
        self._drop_expired()
        now = self._clock()
        return [p.as_dict(now) for p in self._pending.values()]

    async def approve(self, action_id: str) -> dict:
        """Run a pending action. Only call this on behalf of an admin."""
        self._drop_expired()
        pending = self._pending.pop(action_id, None)
        if pending is None:
            return {"error": "not_found", "message": "Unknown or expired request."}
        return await self.call(
            pending.tool, pending.args, pending.caller, _approved=True
        )

    def reject(self, action_id: str) -> bool:
        pending = self._pending.pop(action_id, None)
        if pending is None:
            return False
        self.audit.record(
            tool=pending.tool,
            args=pending.args,
            caller=pending.caller,
            outcome="rejected",
            detail=pending.summary,
        )
        return True

    def _drop_expired(self) -> None:
        now = self._clock()
        for action_id in [i for i, p in self._pending.items() if p.expires <= now]:
            del self._pending[action_id]

    # ---- panel -------------------------------------------------------------

    def describe(self) -> list[dict[str, Any]]:
        """Module and tool list for the panel."""
        return [
            {
                "id": module.id,
                "name": module.name or module.id,
                "description": module.description,
                "enabled": self.is_enabled(module.id),
                "tools": [
                    {
                        "name": spec.full_name,
                        "description": spec.description,
                        "risk": spec.risk.name.lower(),
                    }
                    for spec in sorted(module.tools(), key=lambda s: s.name)
                ],
            }
            for module in self._modules.values()
        ]
