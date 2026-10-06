"""Shield and melee helpers for the threat response and the fight skills (composed from motor primitives).

The motor layer has no "hit this mob" or "raise the shield" primitive (requests in
docs/modules/skills_survival.md), so these compose ``items.select``, relative looks, the HUD
attack-cooldown indicator and ``body.attack`` / ``body.use``, the way the endgame and Nether
fight helpers do:

* :class:`ShieldStance` holds use for the offhand shield. In 1.16.1 the main hand's use action
  comes first, so the main hand must hold an item with no use action. An axe has none except
  stripping a log, so with the axe held use reaches the shield (fact
  ``axe.use_passes_to_offhand``; untested, conservative true: if wrong, use does nothing, which
  is no worse than swapping to an inert item, since a swap restarts the axe's cooldown and leaves
  the player unshielded through it). With the fact false, or another item held, the stance
  selects an inert hotbar item (``motor.inert_use_items``) or an empty slot. A targeted block
  whose use would be dangerous (a bed outside the Overworld, a guarded container) or that the
  axe would strip refuses the stance. Holding use is a key: pausing (move-pause-check) releases
  it, so the stance is raised after the last pause and re-raised after any primitive that paused.
* :func:`strike` swings once at a detection: only with the weapon's full cooldown (the HUD
  indicator, else the fact's ticks since the last swing or selection), after one coarse turn
  onto it, when the nearest entity on the crosshair line is the target and no piglin, zombified
  piglin, enderman or iron golem is near the line (``gate.piglin.never_hit``, the zombified
  piglin group anger, ``gate.enderman.never_look_at_head``). The shield is lowered first (fact
  ``shield.no_attack_while_blocking``, conservative: attacking while blocking does nothing).
* :func:`select_axe` holds the best axe carried; never a sword (``gate.weapon.no_sword``).

Hits are never assumed: callers count kills from the death subtitle and the detection's
disappearance (:func:`kill_seen`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from rsg.core.body import KeyState, LookMode
from rsg.core.items import SlotState, is_sword
from rsg.core.observation import Detection, ObsChannel
from rsg.core.units import Facing, wrap_degrees
from rsg.motor.context import F3, HUD
from rsg.motor.primitives.blocks import guard_use_target
from rsg.motor.sense import Snapshot

from .base import SurvivalRun
from .hearing import NEUTRAL_UNLESS_ANGRY, class_of_detection, heard

DETECTIONS = ObsChannel.DETECTIONS
SUBTITLES = ObsChannel.SUBTITLES
SHIELD = "minecraft:shield"
PROTECTED_PREFIXES = ("entity.minecraft.piglin", "entity.minecraft.zombified_piglin", "entity.minecraft.enderman", "entity.minecraft.iron_golem")
STRIPPABLE = ("_log", "_stem", "_wood", "_hyphae")


def has_shield(s: Snapshot) -> bool:
    off = s.offhand
    return off is not None and off.stack is not None and off.stack.item == SHIELD


def inert_slot(run: SurvivalRun, s: Snapshot) -> int | None:
    """A hotbar slot whose item has no use action (or an empty slot): use then reaches the shield."""
    hb = s.hotbar
    if hb is None:
        return None
    for i, sl in enumerate(hb):
        if sl.stack is not None and run.mc.facts.is_inert_use_item(sl.stack.item):
            return i
    for i, sl in enumerate(hb):
        if sl.state is SlotState.EMPTY:
            return i
    return None


@dataclass
class FightState:
    weapon: str | None = None
    ready_tick: int | None = None  # IGT tick from which the weapon's cooldown is full
    swings: int = 0
    landed: int = 0
    refused: list[str] = field(default_factory=list)


class ShieldStance:
    """Hold the offhand shield up toward a facing (see the module docstring)."""

    def __init__(self, run: SurvivalRun, fs: FightState | None = None) -> None:
        self.run = run
        self.fs = fs
        self._up = False
        self.raised_tick: int | None = None  # IGT tick use was pressed (the shield blocks after the raise delay)

    @property
    def up(self) -> bool:
        """Use is held for the shield (a pause or another primitive releasing the keys lowers it)."""
        return self._up and bool(self.run.mc.keys.use)

    @up.setter
    def up(self, value: bool) -> None:
        self._up = bool(value)

    def ready(self) -> bool:
        """Raised long enough to block (fact ``shield.raise_delay_s``)."""
        if not self.up or self.raised_tick is None:
            return False
        return self.run.now_tick() - self.raised_tick > self.run.mc.facts.shield_raise_ticks

    def ready_at(self, tick: int | None) -> bool:
        """Was the shield up and past its raise delay at IGT ``tick`` (a frame's capture tick: what a
        lagging frame shows happened then)? ``None``: now."""
        if tick is None:
            return self.ready()
        if not self.up or self.raised_tick is None:
            return False
        return tick - self.raised_tick > self.run.mc.facts.shield_raise_ticks

    async def raise_(self, facing: Facing | None = None) -> bool:
        run = self.run
        s = await run.snap(F3, HUD)
        if not has_shield(s):
            self.up = False
            return False
        if facing is not None and s.facing is not None:
            dy = wrap_degrees(facing.yaw - s.facing.yaw)
            dp = facing.pitch - s.facing.pitch
            if abs(dy) > 2.0 or abs(dp) > 2.0:
                await run.mc.ensure_running()
                await run.mc.body.look(dy, dp, LookMode.REL)
                s = await run.snap(F3, HUD)
        held = s.held_item()
        passes = run.facts.axe_use_passes_to_offhand
        axe_ok = held is not None and held in run.cfg.axes and passes
        if held is not None and not axe_ok and not run.mc.facts.is_inert_use_item(held):
            # an axe when use passes through it (its cooldown keeps charging for a swing), else an inert item
            axe_slot = next((i for a in run.cfg.axes if passes and (i := s.hotbar_index_of(a, any_variant=True)) is not None), None)
            slot = axe_slot if axe_slot is not None else inert_slot(run, s)
            if slot is None:
                self.up = False
                return False
            await run.mc.ensure_running()
            await run.mc.body.select_slot(slot)
            s = await run.snap(F3, HUD)
            if s.selected_slot != slot:
                self.up = False
                return False
            if self.fs is not None:
                self.fs.ready_tick = None  # a slot change restarts the weapon's cooldown
        try:
            guard_use_target(run.mc, s)
        except Exception:  # noqa: BLE001 - a dangerous targeted block: no use press
            self.up = False
            return False
        tb = s.targeted_block_id
        if tb is not None and any(x in tb for x in STRIPPABLE) and s.held_item() in run.cfg.axes:
            self.up = False  # the axe would strip the log instead
            return False
        if not (self.up and run.mc.keys.use):
            self.raised_tick = run.now_tick()
        await run.mc.set_keys(run.mc.keys.model_copy(update={"use": True}))
        self.up = True
        return True

    async def lower(self) -> None:
        if self.run.mc.keys.use and not self.run.ctx.clock.paused:
            await self.run.mc.set_keys(self.run.mc.keys.model_copy(update={"use": False}))
        self.up = False
        self.raised_tick = None

    async def hold(self, ticks: int, facing: Facing | None = None) -> bool:
        """Raise (or keep) the shield toward ``facing`` and let ``ticks`` pass."""
        ok = self.up or await self.raise_(facing)
        await self.run.mc.wait(ticks)
        return ok


async def select_axe(run: SurvivalRun, fs: FightState) -> str | None:
    """Hold the best axe carried (hotbar first, then the verified inventory); None without one."""
    s = await run.snap(HUD)
    inv = run.view.inventory
    for axe in run.cfg.axes:
        if is_sword(axe):
            continue
        if s.hotbar_index_of(axe, any_variant=True) is None and not (inv.known and inv.count(axe) > 0):
            continue
        held = s.held_item()
        if held == axe:
            fs.weapon = axe
            return axe
        r = await run.m.items.select(axe, any_variant=True)
        if r.ok:
            run.keep(r)
            fs.weapon = axe
            fs.ready_tick = run.now_tick() + run.facts.axe_cooldown_ticks(axe)
            return axe
    return None


def protected_near(dets: tuple[Detection, ...] | None, yaw_off: float, pitch_off: float, distance: float | None, cone: float) -> Detection | None:
    """A protected mob (piglin, zombified piglin, enderman, golem) near the line of a swing and not
    farther than the target; one in view with unknown offsets refuses too (fail closed)."""
    td = math.inf if distance is None else distance + 0.5
    for d in dets or ():
        if not any(d.cls.startswith(p) for p in PROTECTED_PREFIXES):
            continue
        if d.yaw_offset_deg is None or d.pitch_offset_deg is None:
            return d
        if abs(d.yaw_offset_deg - yaw_off) <= cone and abs(d.pitch_offset_deg - pitch_off) <= cone and (d.distance_est is None or d.distance_est <= td):
            return d
    return None


def first_on_line(dets: tuple[Detection, ...] | None, cone: float) -> Detection | None:
    """The nearest entity detection within ``cone`` of the crosshair."""
    near = [d for d in dets or () if d.cls.startswith("entity.") and d.yaw_offset_deg is not None and d.pitch_offset_deg is not None and abs(d.yaw_offset_deg) <= cone and abs(d.pitch_offset_deg) <= cone]
    if not near:
        return None
    return min(near, key=lambda d: d.distance_est if d.distance_est is not None else -1.0)


def cooldown_ready(run: SurvivalRun, fs: FightState, s: Snapshot) -> bool:
    cd = s.hud.attack_cooldown if s.hud is not None else None
    if cd is not None:
        return cd >= run.cfg.fight_cooldown_full
    return fs.ready_tick is None or run.now_tick() >= fs.ready_tick


def _refind(s: Snapshot, ref: Detection) -> Detection | None:
    want = class_of_detection(ref.cls)
    dets = [d for d in s.detections or () if class_of_detection(d.cls) == want]
    if not dets:
        return None
    if ref.track_id is not None:
        for d in dets:
            if d.track_id == ref.track_id:
                return d
    with_off = [d for d in dets if d.yaw_offset_deg is not None and d.pitch_offset_deg is not None]
    if with_off:
        return min(with_off, key=lambda d: math.hypot(d.yaw_offset_deg or 0.0, d.pitch_offset_deg or 0.0))
    return dets[0]


async def strike(run: SurvivalRun, fs: FightState, stance: ShieldStance | None, target: Detection) -> bool:
    """One full-cooldown swing at ``target`` (see the module docstring). True when the attack was pressed."""
    cls = class_of_detection(target.cls)
    if cls in NEUTRAL_UNLESS_ANGRY:
        fs.refused.append(target.cls)
        return False
    s = await run.snap(F3, HUD, DETECTIONS)
    if s.detections is None or s.facing is None:
        return False  # no blind swing
    cur = _refind(s, target)
    if cur is None or cur.yaw_offset_deg is None or cur.pitch_offset_deg is None:
        return False
    reach = run.mc.facts.entity_reach
    if cur.distance_est is not None and cur.distance_est > reach + 0.3:
        return False
    if fs.weapon is not None and s.held_item() != fs.weapon:
        # the stance held an inert item: take the axe back (its cooldown restarts)
        if stance is not None and stance.up:
            await stance.lower()
        r = await run.m.items.select(fs.weapon, any_variant=True)
        run.keep(r)
        fs.ready_tick = run.now_tick() + run.facts.axe_cooldown_ticks(fs.weapon)
        return False
    if not cooldown_ready(run, fs, s):
        return False
    blocker = protected_near(s.detections, cur.yaw_offset_deg, cur.pitch_offset_deg, cur.distance_est, run.cfg.fight_guard_cone_deg)
    if blocker is not None:
        fs.refused.append(blocker.cls)
        return False
    if stance is not None and stance.up and run.facts.no_attack_while_blocking:
        await stance.lower()
    await run.mc.ensure_running()
    await run.mc.body.look(cur.yaw_offset_deg, cur.pitch_offset_deg, LookMode.REL)
    s2 = await run.snap(F3, DETECTIONS)
    if s2.detections is None:
        return False
    first = first_on_line(s2.detections, run.cfg.fight_aim_tol_deg)
    if first is None or class_of_detection(first.cls) != cls:
        if first is not None:
            fs.refused.append(first.cls)
        return False
    blocker = protected_near(s2.detections, first.yaw_offset_deg or 0.0, first.pitch_offset_deg or 0.0, first.distance_est, run.cfg.fight_guard_cone_deg)
    if blocker is not None:
        fs.refused.append(blocker.cls)
        return False
    held = s2.held_item() if s2.hud is not None else None
    if held is not None and is_sword(held):
        return False  # gate.weapon.no_sword
    await run.mc.ensure_running()
    await run.mc.body.attack(1)
    fs.swings += 1
    fs.ready_tick = run.now_tick() + run.facts.axe_cooldown_ticks(fs.weapon)
    run.add_evidence([s2.detection_evidence(f"{first.cls} on the crosshair for a swing ({first.distance_est} blocks)")])
    return True


def kill_seen(run: SurvivalRun, s: Snapshot, mob_class: str, *, within_s: float = 1.5) -> bool:
    """The class's death subtitle is on screen and fresh."""
    lang = run.ctx.extras.get("lang")
    return bool(heard(s.subtitles, mob_class, kinds=("death",), max_age_s=within_s, lang=lang))


def hurt_seen(run: SurvivalRun, s: Snapshot, mob_class: str, *, within_s: float = 0.6) -> bool:
    lang = run.ctx.extras.get("lang")
    return bool(heard(s.subtitles, mob_class, kinds=("hurt",), max_age_s=within_s, lang=lang))


async def release_keys(run: SurvivalRun) -> None:
    """Release everything (the stance included) unless the world is paused (pausing already did)."""
    if not run.ctx.clock.paused and run.ctx.body.lease_active:
        await run.mc.set_keys(KeyState())


__all__ = [
    "FightState",
    "ShieldStance",
    "cooldown_ready",
    "first_on_line",
    "has_shield",
    "hurt_seen",
    "inert_slot",
    "kill_seen",
    "protected_near",
    "release_keys",
    "select_axe",
    "strike",
]
