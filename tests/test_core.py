"""Tests for the security core. No Home Assistant instance is needed here."""

from datetime import datetime, timedelta

import pytest
import voluptuous as vol

from custom_components.warmind.core import (
    AuditLog,
    Caller,
    ConfirmationRequired,
    Module,
    PolicyDenied,
    PolicyEngine,
    PolicySettings,
    Registry,
    Risk,
    Source,
    ToolError,
    tool,
)
from custom_components.warmind.core.audit import redact
from custom_components.warmind.core.habits import find_habits
from custom_components.warmind.core.netguard import address_is_local, url_is_local

CHAT = Caller(source=Source.CHAT, user_id="u1", is_admin=True)
VOICE = Caller(source=Source.VOICE)
FACE = Caller(source=Source.FACE, label="face:anna@porch")
TIMER = Caller(source=Source.SCHEDULE)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Demo(Module):
    id = "demo"
    name = "Demo"

    def __init__(self) -> None:
        super().__init__()
        self.danger_runs = 0

    @tool(description="Echo text", parameters={vol.Required("text"): str})
    async def echo(self, ctx, text):
        return {"text": text}

    @tool(description="Something sensitive", risk=Risk.SENSITIVE)
    async def danger(self, ctx):
        self.danger_runs += 1
        return {"done": True}

    @tool(
        description="Decides its risk at run time",
        parameters={vol.Required("level"): int},
        risk=Risk.CONTROL,
    )
    async def escalate(self, ctx, level):
        ctx.require(Risk(level), "escalated thing")
        return {"ok": True}

    @tool(description="Always refuses")
    async def refuse(self, ctx):
        raise ToolError("not exposed")

    @tool(description="Has a bug")
    async def boom(self, ctx):
        raise RuntimeError("secret internal detail")

    @tool(description="Takes a secret", parameters={vol.Required("pin"): str})
    async def with_pin(self, ctx, pin):
        return {"ok": True}


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def setup(clock):
    policy = PolicyEngine(PolicySettings(enabled_modules={"demo"}), clock=clock)
    audit = AuditLog()
    asked = []
    registry = Registry(
        policy, audit, confirmation_ttl=120, on_pending=asked.append, clock=clock
    )
    demo = Demo()
    registry.add_module(demo)
    return registry, demo, audit, asked


# ---- policy ------------------------------------------------------------------


def _spec(registry, name):
    return next(s for s in registry.enabled_tools() if s.name == name)


def test_policy_decisions(setup):
    registry, *_ = setup
    policy, spec = registry.policy, _spec(registry, "echo")

    for caller in (CHAT, VOICE, FACE, TIMER):
        policy.check(spec, Risk.READ, caller, False, "x")
        policy.check(spec, Risk.CONTROL, caller, False, "x")

    for risk in (Risk.SENSITIVE, Risk.ADMIN):
        for caller in (CHAT, VOICE):  # a person is present: ask them
            with pytest.raises(ConfirmationRequired):
                policy.check(spec, risk, caller, False, "x")
        for caller in (FACE, TIMER):  # nobody to ask: refuse
            with pytest.raises(PolicyDenied):
                policy.check(spec, risk, caller, False, "x")
        policy.check(spec, risk, VOICE, True, "x")  # approved by a human


def test_disabled_module_is_denied_even_when_approved(setup):
    registry, *_ = setup
    spec = _spec(registry, "echo")
    registry.policy.settings.enabled_modules.clear()
    with pytest.raises(PolicyDenied):
        registry.policy.check(spec, Risk.READ, CHAT, True, "x")
    assert registry.enabled_tools() == []


def test_paranoid_mode_asks_for_everyday_control(setup):
    registry, *_ = setup
    registry.policy.settings.auto_allow_max = Risk.READ
    with pytest.raises(ConfirmationRequired):
        registry.policy.check(_spec(registry, "echo"), Risk.CONTROL, CHAT, False, "x")


@pytest.mark.parametrize(
    ("domain", "service", "device_class", "expected"),
    [
        ("light", "turn_on", None, Risk.CONTROL),
        ("lock", "lock", None, Risk.CONTROL),
        ("lock", "unlock", None, Risk.SENSITIVE),
        ("lock", "open", None, Risk.SENSITIVE),
        ("alarm_control_panel", "alarm_arm_away", None, Risk.CONTROL),
        ("alarm_control_panel", "alarm_disarm", None, Risk.SENSITIVE),
        ("cover", "open_cover", "garage", Risk.SENSITIVE),
        ("cover", "set_cover_position", "gate", Risk.SENSITIVE),
        ("cover", "close_cover", "garage", Risk.CONTROL),
        ("cover", "open_cover", "blind", Risk.CONTROL),
        ("cover", "open_cover", None, Risk.CONTROL),
    ],
)
def test_action_risk(domain, service, device_class, expected):
    assert PolicyEngine.action_risk(domain, service, device_class) == expected


async def test_rate_limit(setup, clock):
    registry, *_ = setup
    registry.policy.settings.rate_limit_per_minute = 3
    for _ in range(3):
        assert await registry.call("demo__echo", {"text": "a"}, VOICE) == {"text": "a"}
    assert (await registry.call("demo__echo", {"text": "a"}, VOICE))["error"] == "denied"
    # A different source has its own budget.
    assert await registry.call("demo__echo", {"text": "a"}, CHAT) == {"text": "a"}
    clock.now += 61
    assert await registry.call("demo__echo", {"text": "a"}, VOICE) == {"text": "a"}


# ---- registry ----------------------------------------------------------------


async def test_call_validates_arguments(setup):
    registry, *_ = setup
    assert await registry.call("demo__echo", {"text": "hi"}, VOICE) == {"text": "hi"}
    assert (await registry.call("demo__echo", {}, VOICE))["error"] == "invalid_arguments"
    assert (await registry.call("demo__echo", {"text": "a", "extra": 1}, VOICE))[
        "error"
    ] == "invalid_arguments"
    assert (await registry.call("demo__nope", {}, VOICE))["error"] == "unknown_tool"


async def test_sensitive_call_waits_for_a_human(setup):
    registry, demo, audit, asked = setup
    result = await registry.call("demo__danger", {}, VOICE)
    assert result["status"] == "needs_confirmation"
    assert demo.danger_runs == 0
    assert len(asked) == 1
    # The model must never learn the id it would need to approve itself.
    assert asked[0].id not in str(result)

    # Asking again does not pile up requests.
    await registry.call("demo__danger", {}, VOICE)
    assert len(registry.pending()) == 1

    assert await registry.approve(asked[0].id) == {"done": True}
    assert demo.danger_runs == 1
    # An approval is single use.
    assert (await registry.approve(asked[0].id))["error"] == "not_found"
    assert demo.danger_runs == 1
    assert [r["outcome"] for r in audit.recent()][:1] == ["approved"]


async def test_sensitive_call_from_face_or_timer_is_refused(setup):
    registry, demo, _, asked = setup
    for caller in (FACE, TIMER):
        assert (await registry.call("demo__danger", {}, caller))["error"] == "denied"
    assert demo.danger_runs == 0
    assert asked == []


async def test_pending_request_expires(setup, clock):
    registry, demo, _, asked = setup
    await registry.call("demo__danger", {}, VOICE)
    clock.now += 121
    assert registry.pending() == []
    assert (await registry.approve(asked[0].id))["error"] == "not_found"
    assert demo.danger_runs == 0


async def test_reject(setup):
    registry, demo, audit, asked = setup
    await registry.call("demo__danger", {}, VOICE)
    assert registry.reject(asked[0].id) is True
    assert registry.reject(asked[0].id) is False
    assert (await registry.approve(asked[0].id))["error"] == "not_found"
    assert demo.danger_runs == 0
    assert audit.recent()[0]["outcome"] == "rejected"


async def test_tool_can_escalate_at_run_time(setup):
    registry, _, _, asked = setup
    assert await registry.call("demo__escalate", {"level": 1}, FACE) == {"ok": True}
    assert (await registry.call("demo__escalate", {"level": 2}, FACE))["error"] == "denied"
    result = await registry.call("demo__escalate", {"level": 2}, VOICE)
    assert result["status"] == "needs_confirmation"
    assert asked[0].summary == "escalated thing"
    assert await registry.approve(asked[0].id) == {"ok": True}


async def test_tool_error_is_final_and_bugs_do_not_leak(setup):
    registry, *_ = setup
    refused = await registry.call("demo__refuse", {}, CHAT)
    assert refused == {"error": "tool_error", "message": "not exposed"}
    crashed = await registry.call("demo__boom", {}, CHAT)
    assert crashed["error"] == "internal_error"
    assert "secret" not in str(crashed)


async def test_pending_requests_are_capped(setup):
    registry, *_ = setup
    for level in range(12):
        # different args each time, so each is a separate request
        await registry.call("demo__escalate", {"level": 2, "x": level}, VOICE)
    # invalid args never reach the queue
    assert registry.pending() == []
    registry.policy.settings.rate_limit_per_minute = 1000

    class Many(Module):
        id = "many"

        @tool(description="x", parameters={vol.Required("n"): int}, risk=Risk.SENSITIVE)
        async def act(self, ctx, n):
            return {}

    registry.add_module(Many())
    registry.policy.settings.enabled_modules.add("many")
    results = [await registry.call("many__act", {"n": n}, CHAT) for n in range(12)]
    assert len(registry.pending()) == 10
    assert results[-1]["error"] == "denied"


def test_module_ids_are_checked(setup):
    registry, *_ = setup
    with pytest.raises(ValueError):
        registry.add_module(Demo())  # duplicate

    class Bad(Module):
        id = "Bad-Id"

    with pytest.raises(ValueError):
        registry.add_module(Bad())


# ---- audit -------------------------------------------------------------------


async def test_audit_records_everything_and_hides_secrets(setup):
    registry, _, audit, _ = setup
    await registry.call("demo__with_pin", {"pin": "1234"}, VOICE)
    await registry.call("demo__danger", {}, FACE)
    newest, older = audit.recent(2)
    assert newest["outcome"] == "denied" and newest["label"] == "face:anna@porch"
    assert older["outcome"] == "allowed" and older["args"] == {"pin": "***"}


def test_redact():
    assert redact({"a": {"access_token": "abc", "name": "x"}}) == {
        "a": {"access_token": "***", "name": "x"}
    }
    assert len(redact("x" * 500)) == 201


# ---- offline guard -----------------------------------------------------------


@pytest.mark.parametrize(
    ("address", "local"),
    [
        ("127.0.0.1", True),
        ("192.168.1.20", True),
        ("10.0.0.5", True),
        ("172.16.4.4", True),
        ("fd12:3456::1", True),
        ("8.8.8.8", False),
        ("2606:4700::1111", False),
        ("not-an-ip", False),
    ],
)
def test_address_is_local(address, local):
    assert address_is_local(address) is local


def test_url_is_local():
    assert url_is_local("http://192.168.1.10:8080")
    assert url_is_local("http://127.0.0.1:8080")
    assert not url_is_local("http://8.8.8.8:8080")
    assert not url_is_local("ftp://192.168.1.10")
    assert not url_is_local("not a url")


# ---- habits ------------------------------------------------------------------


def test_find_habits():
    start = datetime(2026, 11, 1)
    changes = []
    for day in range(14):
        base = start + timedelta(days=day)
        # hall light on at about 06:40 on 12 of 14 days
        if day not in (3, 9):
            changes.append(("light.hall", "on", base.replace(hour=6, minute=38 + day % 5)))
        # random noise
        changes.append(("light.attic", "on", base.replace(hour=(day * 5) % 24, minute=7)))
    habits = find_habits(changes, 14)
    assert len(habits) == 1
    habit = habits[0]
    assert habit["entity_id"] == "light.hall" and habit["state"] == "on"
    assert habit["days_seen"] == 12 and habit["support"] == 0.86
    assert habit["typical_time"] == "06:39"
    assert find_habits([], 14) == []
