"""2026-10-09 [portal-live], live S2_portal v5 (attempt 20261009-114939): the player died in lava that a mined pool rim
let out. Two of the links were Direct's: (1) build_portal, preempted by the health-drop alarm (health 20 -> 16), was
re-issued into the lava without the model seeing it (16 -> 7); (2) the model's remedy, "hotbar 2; look dpitch=65;
use" (water at the feet), ended after the look with ``direct.damaged`` (7 -> 3) because the player kept burning, and
the next call came too late. Now a step cut while the player was losing health is handed back to the model (YIELDED
"damaged ... not re-issued"), and a primitives call decided while the player is already being hurt is not stopped by
the next hit (``damage_stop`` False; the loss is reported)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from rsg.core.outcome import Outcome


def _planner(hp_now: float) -> tuple[Any, list[Any]]:
    from rsg.commander.direct import DirectPlanner

    p = object.__new__(DirectPlanner)
    calls: list[Any] = []
    p.spatial = None
    p.issued_call_id = "c1"
    p.receipts = None
    p.ticks_used = 0
    p.reissues = 0
    p.advisor = object()  # advisory control (the pure arm)
    p.monitor = SimpleNamespace(steps={})
    p._submit = lambda: calls.append(("submit",))
    p._finish = lambda result, reason, detail, view: calls.append(("finish", result, reason))
    p.line = lambda *a, **k: None
    p._state = lambda view: {"hp": hp_now}
    return p, calls


def _item(hp_before: float) -> Any:
    from rsg.commander.direct import Item

    plan = SimpleNamespace(uid="u1", step=SimpleNamespace(op="build_portal"), expects=(), budget_ticks=3600, calls=[SimpleNamespace(skill="portal.prepare_pool")])
    return Item("skill", [], plan, 1, before={"hp": hp_before})


def _preempted() -> Outcome:
    call = SimpleNamespace(call_id="c1", skill="portal.prepare_pool")
    return Outcome.cancelled(call, "core.preempted", "body lease revoked")


def test_a_step_preempted_while_losing_health_is_not_reissued() -> None:
    p, calls = _planner(hp_now=16.0)
    p.cur = _item(hp_before=20.0)
    p.on_outcome(_preempted(), view=None)
    assert calls and calls[0][0] == "finish" and calls[0][1] == "YIELDED", calls
    assert "damaged (health 20 -> 16)" in calls[0][2] and "not re-issued" in calls[0][2]


def test_a_step_preempted_without_damage_is_still_reissued() -> None:
    p, calls = _planner(hp_now=20.0)
    p.cur = _item(hp_before=20.0)
    p.on_outcome(_preempted(), view=None)
    assert calls == [("submit",)]


class _Mc:
    def __init__(self, clock: Any, healths: list[float]) -> None:
        self.clock, self.healths, self.released = clock, list(healths), 0

    async def snap_motor(self, *need: Any) -> Any:
        h = self.healths.pop(0) if len(self.healths) > 1 else self.healths[0]
        return SimpleNamespace(health=h, position=None, facing=None)

    async def wait(self, n: int) -> None:
        self.clock.t += n

    async def release(self) -> None:
        self.released += 1

    async def set_keys(self, keys: Any) -> None:
        return None

    def holding(self, keys: Any) -> Any:
        import contextlib

        @contextlib.asynccontextmanager
        async def cm() -> Any:
            yield

        return cm()


def _ctx(clock: Any) -> Any:
    async def capture() -> None:
        return None

    return SimpleNamespace(call=SimpleNamespace(call_id="c1", skill="direct.prims", abort_conditions=()), clock=SimpleNamespace(igt_ticks=lambda: clock.t), body=SimpleNamespace(capture=capture), views=SimpleNamespace(latest=lambda: None), predicates=None)


async def test_a_call_decided_while_burning_is_not_stopped_by_the_next_hit() -> None:
    """The escape move (or the water pour) runs to its end while the burn goes on; the loss is counted."""
    from rsg.commander.direct_skill import DirectPrims, PrimAction, PrimsParams

    clock = SimpleNamespace(t=0)
    mc = _Mc(clock, [5.0, 3.0])  # one read per segment (an ungated move reads every 40 ticks)
    a = PrimAction(do="move", keys=("back",), ticks=60)
    p = PrimsParams(actions=[a], hazard_gate=False, chunk_ticks=5, damage_stop=False)
    hp: dict[str, Any] = {"ref": 7.0}
    assert await DirectPrims(None)._one(_ctx(clock), mc, a, p, hp) is None  # type: ignore[arg-type]
    assert clock.t == 60 and hp["lost"] == 4.0 and mc.released == 0


async def test_a_new_hit_still_stops_a_call_decided_unhurt() -> None:
    from rsg.commander.direct_skill import DirectPrims, PrimAction, PrimsParams

    clock = SimpleNamespace(t=0)
    mc = _Mc(clock, [20.0, 16.0])
    a = PrimAction(do="move", keys=("forward",), ticks=60)
    p = PrimsParams(actions=[a], hazard_gate=False, chunk_ticks=5)
    out = await DirectPrims(None)._one(_ctx(clock), mc, a, p, {"ref": 20.0})  # type: ignore[arg-type]
    assert out is not None and out.reason == "direct.damaged" and mc.released == 1


def test_the_planner_asks_for_no_damage_stop_while_the_player_is_hurt() -> None:
    from rsg.commander.direct import DirectPlanner

    p = object.__new__(DirectPlanner)
    p.damaged = True
    assert p._being_hurt(None) is True
    p.damaged = False
    view = SimpleNamespace(hud=SimpleNamespace(known=True, value_or_none=lambda: SimpleNamespace(on_fire=True, in_lava_overlay=False)))
    assert p._being_hurt(view) is True
    view = SimpleNamespace(hud=SimpleNamespace(known=True, value_or_none=lambda: SimpleNamespace(on_fire=False, in_lava_overlay=False)))
    assert p._being_hurt(view) is False
    # health lost within the last HURT_MEMORY_S of game time, though the last action lost none and a new decision cleared
    # the flag (live 2026-10-22: each escape from a lava breach stopped at its first fire tick, and the player died)
    from rsg.commander.direct import HURT_MEMORY_S

    unread = lambda t: SimpleNamespace(clock=SimpleNamespace(igt_ticks=int(t * 20)), hud=SimpleNamespace(known=False))  # noqa: E731
    p.hurt_igt = 100.0
    assert p._being_hurt(unread(100.0 + HURT_MEMORY_S - 1)) is True
    assert p._being_hurt(unread(100.0 + HURT_MEMORY_S + 1)) is False


def test_a_build_portal_timeout_yields_with_how_to_resume() -> None:
    from rsg.core.outcome import OutcomeStatus

    p, _ = _planner(hp_now=20.0)
    p.cur = _item(hp_before=20.0)
    p.sliced = False
    p.cfg = SimpleNamespace(advisory=SimpleNamespace(slice_s=60.0))
    out = SimpleNamespace(status=OutcomeStatus.FAILED, reason="core.timeout", detail="tick budget 3112 exceeded")
    why = p._yield_why(out, None)
    assert why is not None and "budget ran out mid-work" in why and "build_portal again continues it" in why


def test_a_portal_step_at_its_pool_is_not_on_the_short_leash_for_the_pools_lava():
    """main 49f4a20's short leash (every skill hands back within 1 s near lava) would cut build_portal at every pool:
    the pool's lava in view is expected there; damage, fire or burning still puts it on the leash."""
    from rsg.commander.advisory import Advisory, AdvisoryBus, danger_near
    from rsg.commander.config import AdvisoryConfig
    from rsg.commander.direct import POOL_LAVA_MARKERS, POOL_OPS

    now = [100.0]
    bus = AdvisoryBus(AdvisoryConfig(), now=lambda: now[0])
    bus.post(Advisory("alarm", "alarm.lava_in_view", "warn", "lava at 1.4 blocks (margin 2)", igt_s=100.0, last_s=100.0))
    assert "build_portal" in POOL_OPS
    assert danger_near(bus, 10.0) and not danger_near(bus, 10.0, expected=POOL_LAVA_MARKERS)
    bus.post(Advisory("alarm", "alarm.health_drop", "high", "health 20 -> 16 within 1 s", igt_s=100.0, last_s=100.0))
    assert danger_near(bus, 10.0, expected=POOL_LAVA_MARKERS)


async def test_a_new_hit_stops_a_move_also_with_no_safety() -> None:
    """Live 2026-10-16 run 10c: with motor safety 'none' a 30-tick move walked on while angry piglins took 20 -> 4."""
    from rsg.commander.direct_skill import DirectPrims, PrimAction, PrimsParams

    clock = SimpleNamespace(t=0)
    mc = _Mc(clock, [20.0, 16.0])
    mc.no_safety = True
    a = PrimAction(do="move", keys=("forward",), ticks=60)
    p = PrimsParams(actions=[a], hazard_gate=False, chunk_ticks=5)
    out = await DirectPrims(None)._one(_ctx(clock), mc, a, p, {"ref": 20.0})  # type: ignore[arg-type]
    assert out is not None and out.reason == "direct.damaged" and mc.released == 1
