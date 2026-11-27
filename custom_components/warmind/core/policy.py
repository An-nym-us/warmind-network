"""The policy engine: the one place that decides whether a tool call may run.

The LLM is treated as untrusted. It can be confused, or tricked by text it
reads (a calendar entry, a device name). So the rules live here, in ordinary
code the model cannot talk its way around.

The whole decision, in order:

1. The tool's module must be enabled.                         else DENY
2. The caller must be under the rate limit.                    else DENY
3. Risk at or below ``auto_allow_max`` (default CONTROL)       -> ALLOW
4. A human already approved this exact call in the panel       -> ALLOW
5. Nobody is present to ask (timer, face trigger)              -> DENY
6. Otherwise                                                   -> ask a human
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from .tool import Caller, Risk, ToolSpec

# Cover device classes that are a way into the house.
ENTRY_COVER_CLASSES = frozenset({"garage", "door", "gate"})


class PolicyDenied(Exception):
    """The call is refused. Nothing a human does in the panel changes that."""


class ConfirmationRequired(Exception):
    """The call may only run after a human approves it."""

    def __init__(self, summary: str, risk: Risk) -> None:
        super().__init__(summary)
        self.summary = summary
        self.risk = risk


@dataclass
class PolicySettings:
    enabled_modules: set[str] = field(default_factory=set)
    auto_allow_max: Risk = Risk.CONTROL
    rate_limit_per_minute: int = 30


class PolicyEngine:
    def __init__(
        self,
        settings: PolicySettings,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self._clock = clock
        self._calls: dict[str, deque[float]] = {}

    def check(
        self,
        spec: ToolSpec,
        risk: Risk,
        caller: Caller,
        approved: bool,
        summary: str,
    ) -> None:
        """Return if the call may run, otherwise raise."""
        if spec.module_id not in self.settings.enabled_modules:
            raise PolicyDenied(f"The '{spec.module_id}' module is disabled.")
        if risk <= self.settings.auto_allow_max:
            return
        if approved:
            return
        if not caller.interactive:
            raise PolicyDenied(
                f"{summary}: {risk.name.lower()} actions cannot run from "
                f"'{caller.source}' because no person is present to confirm them."
            )
        raise ConfirmationRequired(summary, risk)

    def throttle(self, caller: Caller) -> None:
        """Sliding one-minute window per source. Stops a runaway model."""
        now = self._clock()
        window = self._calls.setdefault(str(caller.source), deque())
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= self.settings.rate_limit_per_minute:
            raise PolicyDenied("Too many tool calls in the last minute. Slow down.")
        window.append(now)

    @staticmethod
    def action_risk(domain: str, service: str, device_class: str | None = None) -> Risk:
        """Risk of calling ``domain.service`` on a device.

        Making the house *more* secure (lock, arm, close) is an everyday
        action. Making it *less* secure (unlock, disarm, open) is SENSITIVE.
        """
        if domain == "lock":
            return Risk.CONTROL if service == "lock" else Risk.SENSITIVE
        if domain == "alarm_control_panel":
            return Risk.CONTROL if service.startswith("alarm_arm") else Risk.SENSITIVE
        if domain == "cover" and device_class in ENTRY_COVER_CLASSES:
            return Risk.CONTROL if service in ("close_cover", "stop_cover") else Risk.SENSITIVE
        return Risk.CONTROL
