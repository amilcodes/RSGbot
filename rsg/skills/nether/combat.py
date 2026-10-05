"""Melee and shield helpers for the bunker and the enderman cell (Track A, verified).

The motor library has no "hit this mob" primitive, so the two fighting skills share these:

* :func:`best_weapon` - the best axe held (never a sword: ``gate.weapon.no_sword``);
* :func:`raise_shield` / :func:`lower_shield` - hold use with a shield in the offhand while the
  main hand holds an item with no use action on the targeted block (the F3 targeted block is
  checked first: a bed, anchor or container under the crosshair would be used instead);
* :func:`swing_at` - centre the crosshair on a detection (angular offsets, or screen pixels when
  the body aims at screen points) and press attack once, only when the attack cooldown of the
  held axe (fact) has elapsed and no protected mob (piglin, zombified piglin) is nearer the
  crosshair than the target. A hit is never assumed: the caller counts kills from what
  perception shows afterwards (the detection gone, a death subtitle, a drop).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from rsg.core.body import LookMode
from rsg.core.items import is_sword
from rsg.core.observation import Detection
from rsg.core.units import Facing
from rsg.motor.primitives.blocks import guard_use_target
from rsg.motor.sense import Snapshot

from .base import DETECTIONS, F3, HUD, NetherRun
from .reading import ZOMBIFIED, is_piglin

SHIELD = "minecraft:shield"


@dataclass
class FightState:
    """Per-fight bookkeeping: last swing tick (game ticks), swings and the weapon."""

    weapon: str | None = None
    last_swing_tick: int | None = None
    swings: int = 0
    shield_up: bool = False
    blocked: list[str] = field(default_factory=list)


async def best_weapon(run: NetherRun) -> str | None:
    """Select the best axe carried (hotbar or inventory); None when there is none."""
    s = await run.snap(HUD)
    for axe in run.ncfg.axes:
        if is_sword(axe):
            continue
        if s.hotbar_index_of(axe, any_variant=True) is not None or (run.view.inventory.count(axe) or 0) > 0:
            r = await run.m.items.select(axe, any_variant=True)
            if r.ok:
                run.keep(r)
                return axe
    return None


def has_shield(snap: Snapshot) -> bool:
    off = snap.offhand
    return off is not None and off.stack is not None and off.stack.item == SHIELD


async def raise_shield(run: NetherRun, st: FightState, facing: Facing | None = None) -> bool:
    """Face ``facing`` (coarse, no pause: pausing would drop the key) and hold use for the
    offhand shield. Returns False when no shield is in the offhand or the target block is unsafe."""
    s = await run.snap(HUD, F3)
    if not has_shield(s):
        st.shield_up = False
        return False
    if facing is not None and s.facing is not None:
        dy = facing.yaw - s.facing.yaw
        dy = (dy + 180.0) % 360.0 - 180.0
        dp = facing.pitch - s.facing.pitch
        if abs(dy) > 1.0 or abs(dp) > 1.0:
            await run.mc.ensure_running()
            await run.ctx.body.look(dy, dp, LookMode.REL)
            s = await run.snap(HUD, F3)
    held = s.held_item()
    if held is not None and (is_sword(held) or held not in run.ncfg.axes and held != SHIELD and not run.mc.facts.is_inert_use_item(held)):
        # the main hand item would be used instead of the shield: hold the weapon
        if st.weapon is not None:
            run.keep(await run.m.items.select(st.weapon, any_variant=True))
    try:
        guard_use_target(run.mc, s)
    except Exception:  # noqa: BLE001 - a dangerous target block: no use press
        st.shield_up = False
        return False
    tb = s.targeted_block_id
    if tb is not None and ("_stem" in tb or "_log" in tb or "_hyphae" in tb) and s.held_item() in run.ncfg.axes:
        st.shield_up = False  # the axe would strip the targeted stem instead of raising the shield
        return False
    await run.mc.set_keys(run.mc.keys.model_copy(update={"use": True}))
    st.shield_up = True
    return True


async def lower_shield(run: NetherRun, st: FightState) -> None:
    if run.mc.keys.use:
        await run.mc.set_keys(run.mc.keys.model_copy(update={"use": False}))
    st.shield_up = False


def cooldown_left(run: NetherRun, st: FightState) -> int:
    """Game ticks until the held axe's full cooldown (fact) has elapsed since the last swing."""
    if st.last_swing_tick is None:
        return 0
    need = run.nf.axe_cooldown_ticks(st.weapon)
    return max(0, need - (run.now_tick() - st.last_swing_tick))


def protected_near_crosshair(dets: tuple[Detection, ...] | None, target: Detection, cone_deg: float) -> Detection | None:
    """A piglin or zombified piglin nearer than the target and within ``cone_deg`` of the line to it."""
    if not dets:
        return None
    ty, tp = target.yaw_offset_deg or 0.0, target.pitch_offset_deg or 0.0
    td = target.distance_est if target.distance_est is not None else math.inf
    for d in dets:
        if not (is_piglin(d) or d.cls.startswith(ZOMBIFIED)):
            continue
        if d.yaw_offset_deg is None or d.pitch_offset_deg is None:
            return d  # in view, position unknown: refuse
        if abs(d.yaw_offset_deg - ty) <= cone_deg and abs(d.pitch_offset_deg - tp) <= cone_deg and (d.distance_est is None or d.distance_est <= td + 0.5):
            return d
    return None


async def swing_at(run: NetherRun, st: FightState, target: Detection, *, pitch_bias_deg: float = 0.0, allow_enderman: bool = False) -> bool:
    """Aim at ``target`` (``pitch_bias_deg`` below its centre, positive = lower) and attack once.

    Refuses (returns False) while the cooldown runs, when the target is not re-found, or when a
    piglin is near the line of the swing. The shield is lowered for the swing (the caller raises
    it again). Evidence: the detection centred before the attack.
    """
    if cooldown_left(run, st) > 0:
        return False
    s = await run.snap(F3, DETECTIONS)
    dets = s.detections
    blocker = protected_near_crosshair(dets, target, 12.0)
    if blocker is not None:
        st.blocked.append(blocker.cls)
        return False
    f = s.facing
    if f is None or target.yaw_offset_deg is None or target.pitch_offset_deg is None:
        return False
    await lower_shield(run, st)
    goal = Facing(f.yaw + target.yaw_offset_deg, max(-90.0, min(90.0, f.pitch + target.pitch_offset_deg + pitch_bias_deg)))
    dy = (goal.yaw - f.yaw + 180.0) % 360.0 - 180.0
    await run.mc.ensure_running()
    await run.ctx.body.look(dy, goal.pitch - f.pitch, LookMode.REL)
    s2 = await run.snap(F3, DETECTIONS)
    again = _refind(s2, target)
    if again is None:
        return False
    if not allow_enderman and again.cls.startswith("entity.minecraft.enderman"):
        return False
    if protected_near_crosshair(s2.detections, again, 12.0) is not None:
        return False
    if again.yaw_offset_deg is not None and again.pitch_offset_deg is not None:
        err = math.hypot(again.yaw_offset_deg, again.pitch_offset_deg - pitch_bias_deg)
        if err > 8.0:
            # one correction step, then swing only when close to centred
            await run.ctx.body.look(again.yaw_offset_deg, again.pitch_offset_deg + pitch_bias_deg, LookMode.REL)
            s2 = await run.snap(F3, DETECTIONS)
            again = _refind(s2, target)
            if again is None:
                return False
    run.add_evidence([s2.detection_evidence(f"{target.cls} centred for a swing")])
    await run.mc.ensure_running()
    await run.ctx.body.attack(1)
    st.last_swing_tick = run.now_tick()
    st.swings += 1
    return True


async def swing_facing(run: NetherRun, st: FightState, facing: Facing) -> bool:
    """Turn to ``facing`` (one coarse relative turn, no pause) and attack once if the cooldown allows."""
    if cooldown_left(run, st) > 0:
        return False
    s = await run.snap(F3)
    f = s.facing
    if f is None:
        return False
    await lower_shield(run, st)
    dy = (facing.yaw - f.yaw + 180.0) % 360.0 - 180.0
    await run.mc.ensure_running()
    await run.ctx.body.look(dy, facing.pitch - f.pitch, LookMode.REL)
    await run.ctx.body.attack(1)
    st.last_swing_tick = run.now_tick()
    st.swings += 1
    return True


def _refind(s: Snapshot, ref: Detection) -> Detection | None:
    dets = [d for d in (s.detections or ()) if d.cls == ref.cls]
    if not dets:
        return None
    if ref.track_id is not None:
        for d in dets:
            if d.track_id == ref.track_id:
                return d
    # nearest to the crosshair (we just turned toward it)
    return min(dets, key=lambda d: math.hypot(d.yaw_offset_deg or 90.0, d.pitch_offset_deg or 90.0))


async def hold(run: NetherRun, ticks: int) -> None:
    """Wait ``ticks`` game ticks with the held keys unchanged."""
    if ticks > 0:
        await run.mc.wait(ticks)


__all__ = ["FightState", "SHIELD", "best_weapon", "cooldown_left", "has_shield", "hold", "lower_shield", "protected_near_crosshair", "raise_shield", "swing_at", "swing_facing"]

