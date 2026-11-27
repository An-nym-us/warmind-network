"""Audit log: a record of every tool call, whether it ran or not.

Kept in memory for the panel and handed to a ``sink`` callback so the Home
Assistant side can append it to a file and fire an event.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from .tool import Caller

_SECRET_KEY = re.compile(r"pass|token|secret|code|pin|key", re.IGNORECASE)
_MAX_TEXT = 200


def redact(value: Any, key: str = "") -> Any:
    """Hide anything that looks like a secret and trim very long text."""
    if key and _SECRET_KEY.search(key):
        return "***"
    if isinstance(value, dict):
        return {str(k): redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str) and len(value) > _MAX_TEXT:
        return value[:_MAX_TEXT] + "…"
    return value


class AuditLog:
    def __init__(
        self,
        maxlen: int = 500,
        sink: Callable[[dict], None] | None = None,
    ) -> None:
        self._records: deque[dict] = deque(maxlen=maxlen)
        self._sink = sink

    def record(
        self,
        *,
        tool: str,
        args: dict,
        caller: Caller,
        outcome: str,
        detail: str = "",
        duration_ms: int = 0,
    ) -> dict:
        """``outcome`` is one of: allowed, denied, needs_confirmation,
        approved, rejected, invalid, error."""
        entry = {
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "tool": tool,
            "args": redact(args),
            "source": str(caller.source),
            "user_id": caller.user_id,
            "label": caller.label,
            "outcome": outcome,
            "detail": detail[:_MAX_TEXT],
            "duration_ms": duration_ms,
        }
        self._records.append(entry)
        if self._sink is not None:
            self._sink(entry)
        return entry

    def recent(self, count: int = 50) -> list[dict]:
        """Newest first."""
        return list(self._records)[-count:][::-1]
