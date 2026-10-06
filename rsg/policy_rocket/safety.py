"""Safety for the pointing skill: ``rsg.policy_vpt``'s filter, plus the entity and ``use`` rules
an interaction with a pointed-at target needs.

Every tick's action goes through the same chain as the VPT task skills (it is
:meth:`rsg.policy_vpt.skills.LearnedTaskSkill._safe`, reused): Track B ``ActionShield`` ->
task filter -> ``ActionShield`` again. The task filter here is :class:`RocketActionFilter`,
which wraps the VPT :class:`~rsg.policy_vpt.safety.TaskActionFilter` (drop never; inventory,
offhand swap, hotbar and cursor never; attack only on an F3-verified block of the allowed ids
with no protected or hostile entity near the crosshair; no turning toward an enderman) and adds:

==============  =====================================================================================
interaction     extra rule
==============  =====================================================================================
mine            attack only on the caller's ``blocks`` (never chests, barrels, beds, gold blocks,
                spawners, bells, TNT or anything matching them; checked when the call is made)
approach        attack only on grass, ferns, vines and leaves in the way; never ``use``
hunt            attack only with the DETECTIONS channel known (fail closed: no detector, no hit),
                the target class detected under the crosshair (its hitbox's angular extent from
                the fact sizes, at the detected distance) within reach and not behind the F3
                targeted block, no other protected or hostile entity within the 15 degree
                crosshair cone, and no forbidden block targeted
use             ``use`` only on an F3-targeted block of the caller's ``blocks`` within reach, or
                on the target entity detected near the crosshair; never with another entity near
                the crosshair; never attack
==============  =====================================================================================

Protected entities (piglins, zombified piglins, villagers, iron golems, wolves) are never hit
unless the call explicitly targets that class, and only ``policy_rocket.interact_protected``
(which declares the ``attack_golem`` / ``attack_piglin`` gate tags) may. Endermen and end
crystals are never targets. The target class is removed from the hostile list too, so
:class:`~rsg.policy_vpt.safety.AbortWatch` does not abort on the mob being hunted (damage,
falls, fire, lava, screens and other hostiles still stop the skill).
"""

from __future__ import annotations

import fnmatch
import math
from collections import Counter
from typing import Final

from rsg.motor.context import MotorContext
from rsg.motor.policy.actions import PolicyAction
from rsg.motor.sense import Snapshot
from rsg.perception.detector.entity_sizes import EntitySizeTable
from rsg.policy_vpt.safety import EXPLORE_BLOCKS, HOSTILE_ENTITIES, PROTECTED_ENTITIES, TaskActionFilter, TaskSafety

_COLOURS = ("white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray", "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black")

NEVER_ATTACK_BLOCKS: Final[tuple[str, ...]] = (
    "minecraft:chest",
    "minecraft:trapped_chest",
    "minecraft:ender_chest",
    "minecraft:barrel",
    "minecraft:shulker_box",
    *(f"minecraft:{c}_shulker_box" for c in _COLOURS),
    *(f"minecraft:{c}_bed" for c in _COLOURS),
    "minecraft:gold_block",
    "minecraft:spawner",
    "minecraft:bell",
    "minecraft:tnt",
    "minecraft:end_portal_frame",
    "minecraft:obsidian",
    "minecraft:crafting_table",
    "minecraft:furnace",
)
"""Block ids a mining pattern may never match (a pattern that matches one is refused) and that
a hunting hit may never land on."""

NEVER_TARGET_ENTITIES: Final[tuple[str, ...]] = ("entity.minecraft.enderman", "entity.minecraft.end_crystal")
"""Never a target: looking at an enderman provokes it (the camera filter forbids it); crystals explode."""

BLOCK_IN_FRONT_MARGIN: Final[float] = 0.75
"""A targeted block this much nearer than the detected mob is in front of it (detector distances are coarse)."""
MIN_TARGET_CONE_DEG: Final[float] = 3.0
"""Smallest angular half-extent accepted for "the target is under the crosshair"."""


def pattern_hits_forbidden(pattern: str) -> str | None:
    """The first forbidden block a block-id pattern would match (None when it matches none)."""
    for b in NEVER_ATTACK_BLOCKS:
        if fnmatch.fnmatchcase(b, pattern):
            return b
    return None


def is_protected(entity: str | None) -> bool:
    return entity is not None and any(entity.startswith(p) or p.startswith(entity) for p in PROTECTED_ENTITIES)


def _without(prefixes: tuple[str, ...], target: str | None) -> tuple[str, ...]:
    if target is None:
        return prefixes
    return tuple(p for p in prefixes if not (target.startswith(p) or p.startswith(target)))


def task_safety(interaction: str, *, blocks: tuple[str, ...] = (), target_entity: str | None = None) -> TaskSafety:
    """The VPT :class:`TaskSafety` the wrapped filter and the abort watch use for one call."""
    protected = _without(PROTECTED_ENTITIES, target_entity)
    hostile = _without(HOSTILE_ENTITIES, target_entity)
    if interaction == "mine":
        attack: tuple[str, ...] = tuple(blocks)
    elif interaction == "approach":
        attack = EXPLORE_BLOCKS
    else:  # hunt and use: block attacks never; hunt's entity hits are decided by RocketActionFilter
        attack = ()
    return TaskSafety(attack_blocks=attack, allow_use=False, allow_hotbar=False, protected_entities=protected, hostile_entities=hostile)


class RocketActionFilter:
    """``filter(action, snap) -> narrowed action`` for one ``policy_rocket.interact`` call."""

    def __init__(self, mc: MotorContext, inner: TaskActionFilter, interaction: str, *, blocks: tuple[str, ...] = (), target_entity: str | None = None, reach: float | None = None) -> None:
        self.mc = mc
        self.inner = inner
        self.interaction = interaction
        self.blocks = tuple(blocks)
        self.target_entity = target_entity
        self.reach = float(reach) if reach is not None else float(mc.facts.entity_reach)
        self.vetoes: Counter[str] = Counter()
        facts = getattr(getattr(mc, "ctx", None), "facts", None)
        self._sizes = EntitySizeTable(facts) if facts is not None else None

    # -- checks ------------------------------------------------------------------------------------------------------
    def _near_crosshair(self, snap: Snapshot, prefixes: tuple[str, ...], reach: float) -> list[str]:
        cone = self.inner.safety.crosshair_cone_deg
        hits = []
        for d in snap.detections or ():
            if not any(d.cls.startswith(p) for p in prefixes):
                continue
            if d.distance_est is not None and d.distance_est > reach:
                continue
            if d.yaw_offset_deg is None or d.pitch_offset_deg is None or (abs(d.yaw_offset_deg) <= cone and abs(d.pitch_offset_deg) <= cone):
                hits.append(d.cls)
        return hits

    def target_extent_deg(self, cls: str, distance: float) -> tuple[float, float]:
        """Half the angular (width, height) of an entity's hitbox at ``distance`` (fact sizes);
        the VPT crosshair cone when the size is unknown. A detection's offsets are those of
        the hitbox centre, so a close mob covers the crosshair well off its centre."""
        cone = self.inner.safety.crosshair_cone_deg
        size = self._sizes.size(cls) if self._sizes is not None else None
        if size is None or not size.complete or distance <= 0.0:
            return cone, cone
        return (max(MIN_TARGET_CONE_DEG, math.degrees(math.atan2(size.width / 2.0, distance))), max(MIN_TARGET_CONE_DEG, math.degrees(math.atan2(size.height / 2.0, distance))))  # type: ignore[operator]

    def _target_under_crosshair(self, snap: Snapshot) -> bool:
        block_d = self._block_distance(snap)
        for d in snap.detections or ():
            if self.target_entity is None or not d.cls.startswith(self.target_entity):
                continue
            if d.distance_est is None or d.distance_est > self.reach:
                continue
            if d.yaw_offset_deg is None or d.pitch_offset_deg is None:
                continue
            cy, cp = self.target_extent_deg(d.cls, float(d.distance_est))
            if block_d is not None and block_d < float(d.distance_est) - BLOCK_IN_FRONT_MARGIN:
                continue  # the crosshair ray meets a block before the mob: the hit would dig instead
            if abs(d.yaw_offset_deg) <= cy and abs(d.pitch_offset_deg) <= cp:
                return True
        return False

    def _block_distance(self, snap: Snapshot) -> float | None:
        """Eye to the centre of the F3 targeted block (None when either is unread)."""
        tb, pos = snap.targeted_block, snap.position
        if tb is None or pos is None:
            return None
        eye = self.mc.eye(pos)
        return math.dist((eye.x, eye.y, eye.z), (tb.x + 0.5, tb.y + 0.5, tb.z + 0.5))

    def _block_in_reach(self, snap: Snapshot) -> bool:
        d = self._block_distance(snap)
        return d is not None and d <= float(self.mc.facts.block_reach) + 0.5

    def _others(self) -> tuple[str, ...]:
        s = self.inner.safety
        return s.protected_entities + s.hostile_entities

    def entity_attack_ok(self, snap: Snapshot) -> str | None:
        """None when a hunting hit is allowed now, else the veto name."""
        if snap.detections is None:
            return "attack_no_detections"
        tid = snap.targeted_block_id
        if tid is not None and self._block_in_reach(snap) and tid in NEVER_ATTACK_BLOCKS:
            return "attack_forbidden_block"
        if self._near_crosshair(snap, self._others(), self.reach + 1.0):
            return "attack_other_entity_near_crosshair"
        if not self._target_under_crosshair(snap):
            return "attack_target_not_under_crosshair"
        return None

    def use_ok(self, snap: Snapshot) -> str | None:
        """None when ``use`` is allowed now, else the veto name."""
        others = self._others() if self.target_entity is not None else self._others() + ("entity.minecraft.",)
        if self.target_entity is not None:
            if snap.detections is None:
                return "use_no_detections"
            if self._near_crosshair(snap, others, self.reach + 1.0):
                return "use_other_entity_near_crosshair"
            if self._target_under_crosshair(snap):
                return None
        if self.blocks:
            tid = snap.targeted_block_id
            if snap.f3 is None or tid is None or not self._block_in_reach(snap):
                return "use_no_target_block"
            if not any(fnmatch.fnmatchcase(tid, p) for p in self.blocks):
                return "use_block_not_allowed"
            if self._near_crosshair(snap, others, self.reach + 1.0):
                return "use_entity_near_crosshair"
            return None
        return "use_target_not_under_crosshair"

    # -- the filter ----------------------------------------------------------------------------------------------------
    def __call__(self, a: PolicyAction, snap: Snapshot) -> PolicyAction:
        return self.apply(a, snap)

    def apply(self, a: PolicyAction, snap: Snapshot) -> PolicyAction:
        it = self.interaction
        want_attack = bool(a.keys.attack) and it == "hunt"
        want_use = bool(a.keys.use) and it == "use"
        strip: dict[str, bool] = {}
        if it == "hunt" and a.keys.attack:
            strip["attack"] = False
        if it == "use" and a.keys.use:
            strip["use"] = False
        if it == "use" and a.keys.attack:
            strip["attack"] = False
            self.vetoes["attack_during_use"] += 1
        base = a.model_copy(update={"keys": a.keys.model_copy(update=strip)}) if strip else a
        out = self.inner.apply(base, snap)
        add: dict[str, bool] = {}
        if want_attack:
            why = self.entity_attack_ok(snap)
            if why is None:
                add["attack"] = True
            else:
                self.vetoes[why] += 1
        if want_use:
            why = self.use_ok(snap)
            if why is None:
                add["use"] = True
            else:
                self.vetoes[why] += 1
        if add:
            out = out.model_copy(update={"keys": out.keys.model_copy(update=add)})
        return out
