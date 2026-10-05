"""Melee for the endgame: full-cooldown axe swings at silverfish and at a perched dragon's head.

:func:`strike` selects the axe (never a sword: ``gate.weapon.no_sword``), aims at the
detection (move-pause-check in the pause tier), waits until the HUD attack-cooldown indicator
is full (``cooldown_full``) and swings once. It never jumps (the dragon is immune to critical
hits, and jumping near it risks the head hitbox's launch). :func:`clear_silverfish` swings at
every silverfish within reach until none is seen (an axe one-shots them: fact ``silverfish.health``
against ``axe.stone.damage``).
"""

from __future__ import annotations

import math

from typing import Callable

from rsg.core.observation import Detection, ObsChannel
from rsg.motor.context import F3, HUD
from rsg.core.units import Facing, wrap_degrees
from rsg.motor.sense import Snapshot

from .base import EndgameRun, SkillFailure
from .common import AXES, first_owned

SILVERFISH = "entity.minecraft.silverfish"


async def wait_cooldown(run: EndgameRun, *, max_ticks: int = 40, abort: "Callable[[Snapshot], bool] | None" = None) -> Snapshot | None:
    """Wait until the HUD attack-cooldown indicator reads full (or unknown after the stone-axe
    cooldown fact has passed). ``abort(snapshot)`` returning True stops the wait (None)."""
    need = run.efacts.axe_cooldown_s * 20.0
    waited = 0
    while True:
        s = await run.snap(HUD, ObsChannel.DETECTIONS)
        if abort is not None and abort(s):
            return None
        cd = s.hud.attack_cooldown if s.hud is not None else None
        if cd is not None and cd >= run.ecfg.cooldown_full:
            return s
        if cd is None and waited >= need:
            return s
        if waited >= max_ticks:
            return s
        await run.mc.wait(2)
        waited += 2


async def strike(run: EndgameRun, det: Detection, *, axe: str | None = None, tol_px: float = 6.0, abort: "Callable[[Snapshot], bool] | None" = None) -> bool:
    """One full-cooldown axe swing at ``det``; True when the swing was delivered on target.
    ``abort`` is checked while waiting for the cooldown (a breath cloud reaching the feet)."""
    weapon = axe or await first_owned(run, AXES)
    if weapon is None:
        raise SkillFailure("endgame.missing_items", "no axe to swing")
    sel = run.keep(await run.m.items.select(weapon, any_variant=True))
    if not sel.ok:
        return False
    a = run.keep(await run.m.aim.aim_at_detection(det, tol_px))
    if not a.ok:
        return False
    if await wait_cooldown(run, abort=abort) is None:
        return False
    await run.mc.ensure_running()
    await run.ctx.body.attack(1)
    return True


def _hostile_near(snap: Snapshot, cls: str, radius: float) -> list[Detection]:
    return sorted((d for d in snap.detections_of(cls) if d.distance_est is not None and d.distance_est <= radius), key=lambda d: d.distance_est or 99.0)


async def clear_silverfish(run: EndgameRun, *, radius: float | None = None, max_swings: int = 12, sweep: bool = False) -> int:
    """Swing at silverfish within reach until none is seen; returns the swings made.

    Silverfish are small and hug the player's feet, below the usual view: when one is heard
    or ``sweep`` is set, the camera looks around pitched down to find them."""
    reach = radius if radius is not None else run.efacts.entity_reach + 0.5
    swings = 0
    looked = False
    for _ in range(max_swings):
        s = await run.snap(F3, ObsChannel.DETECTIONS, ObsChannel.SUBTITLES)
        near = _hostile_near(s, SILVERFISH, reach)
        if not near:
            heard = any(sub.key is not None and "silverfish" in sub.key for sub in (s.subtitles or ()))
            if looked or not (heard or sweep):
                return swings
            looked = True
            base = s.facing.yaw if s.facing else 0.0
            for k in range(6):
                await run.m.aim.look_to(Facing(wrap_degrees(base + 60.0 * k), 55.0), tol_deg=5.0, stepping=False)
                s = await run.snap(F3, ObsChannel.DETECTIONS)
                near = _hostile_near(s, SILVERFISH, reach)
                if near:
                    break
            if not near:
                return swings
        looked = False
        if await strike(run, near[0]):
            swings += 1
        await run.mc.wait(2)
    return swings


def nearest_hostile_distance(snap: Snapshot, cls: str) -> float:
    ds = [d.distance_est for d in snap.detections_of(cls) if d.distance_est is not None]
    return min(ds) if ds else math.inf


__all__ = ["SILVERFISH", "clear_silverfish", "nearest_hostile_distance", "strike", "wait_cooldown"]
