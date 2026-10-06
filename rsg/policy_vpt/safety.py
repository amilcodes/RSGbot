"""The safety wrapper around the learned controller.

Three layers, applied by :class:`rsg.policy_vpt.skills.LearnedTaskSkill` on every tick:

1. :class:`rsg.motor.policy.shield.ActionShield` (the existing Track B shield: no swords, no
   breaking underfoot/overhead, no piglin or crystal hits, no dangerous ``use``, no walking
   into lava/voids/drops, forced sneak near edges and with hazards unknown).
2. :class:`TaskActionFilter`, scoped to one task (this module). It enforces the gate tags the
   task skills do *not* declare:

   ==========================  ===============================================================
   input                       rule
   ==========================  ===============================================================
   Esc, F-keys, chat, T, /     impossible: not in VPT's action space, not in ``PolicyAction``,
                               and the runner only calls set_keys / look / select_slot
   drop                        always dropped (never drop items)
   inventory, offhand swap     dropped unless the task allows (no task does)
   use                         dropped unless the task allows (never place blocks, never eat,
                               never open containers; this also rules out shelters, chests,
                               boats, bartering)
   attack                      only while F3 shows a targeted block within block reach of the
                               eye (F3's ray is 20 blocks) whose id matches
                               the task's patterns (never a chest, gold block, bed ...) and no
                               protected or hostile entity is detected near the crosshair;
                               piglins, piglin brutes, zombified piglins, endermen, iron
                               golems, wolves and villagers are never attacked; within a
                               multi-tick chunk, dropped once the camera has turned more than
                               ``attack_drift_deg`` from the checked view (``guard_chunk``)
   camera                      a turn that would bring a detected enderman near the crosshair
                               is zeroed (look_at_enderman)
   sprint                      dropped unless the task allows
   ==========================  ===============================================================

   Every rewrite is counted in :attr:`TaskActionFilter.vetoes`.
3. :class:`AbortWatch`: stops the skill (keys released) when the player takes damage, falls,
   catches fire, sees lava close by, a hostile mob comes near, a screen opens, the player
   dies or leaves the Overworld. Alarms and reflexes preempt the skill through the executor
   (cancellation, lease revocation, an alarm pause); this watch is the skill's own, earlier
   stop so the reflex finds the keys released.

Known gap: the entity checks read the DETECTIONS channel. Without a running detector that
channel is unknown, and F3 in 1.16.1 does not show a targeted entity, so an entity standing
between the crosshair and the targeted block cannot be ruled out. The task skills therefore
run only in the Overworld (no piglins spawn there; zombified piglins only near portals) and
abort when a detected hostile comes near.
"""

from __future__ import annotations

import fnmatch
import math
from collections import Counter
from dataclasses import dataclass
from typing import Final

from rsg.core.observation import HazardKind, ScreenType
from rsg.core.units import Dimension
from rsg.motor.context import MotorContext
from rsg.motor.geometry import distance_to_block
from rsg.motor.policy.actions import PolicyAction
from rsg.motor.sense import Snapshot

from .reasons import reason

PROTECTED_ENTITIES: Final[tuple[str, ...]] = (
    "entity.minecraft.piglin",  # also piglin_brute
    "entity.minecraft.zombified_piglin",
    "entity.minecraft.zombie_pigman",  # pre-1.16 name, in case a detector uses it
    "entity.minecraft.enderman",
    "entity.minecraft.iron_golem",
    "entity.minecraft.wolf",
    "entity.minecraft.villager",
    "entity.minecraft.end_crystal",
)

HOSTILE_ENTITIES: Final[tuple[str, ...]] = (
    "entity.minecraft.zombie",
    "entity.minecraft.husk",
    "entity.minecraft.drowned",
    "entity.minecraft.skeleton",
    "entity.minecraft.stray",
    "entity.minecraft.creeper",
    "entity.minecraft.spider",
    "entity.minecraft.cave_spider",
    "entity.minecraft.witch",
    "entity.minecraft.slime",
    "entity.minecraft.phantom",
    "entity.minecraft.pillager",
    "entity.minecraft.vindicator",
    "entity.minecraft.silverfish",
)

LOG_BLOCKS: Final[tuple[str, ...]] = ("minecraft:*_log", "minecraft:*_wood", "minecraft:*_leaves")
STONE_BLOCKS: Final[tuple[str, ...]] = (
    "minecraft:stone",
    "minecraft:cobblestone",
    "minecraft:andesite",
    "minecraft:diorite",
    "minecraft:granite",
    "minecraft:dirt",
    "minecraft:coarse_dirt",
    "minecraft:grass_block",
    "minecraft:gravel",
    "minecraft:sand",
    "minecraft:*_leaves",
    "minecraft:grass",
    "minecraft:tall_grass",
)
ORE_BLOCKS: Final[tuple[str, ...]] = STONE_BLOCKS + (
    "minecraft:coal_ore",
    "minecraft:iron_ore",
    "minecraft:redstone_ore",
    "minecraft:lapis_ore",
    "minecraft:diamond_ore",
    "minecraft:emerald_ore",
)
EXPLORE_BLOCKS: Final[tuple[str, ...]] = ("minecraft:*_leaves", "minecraft:grass", "minecraft:tall_grass", "minecraft:fern", "minecraft:large_fern", "minecraft:dead_bush", "minecraft:vine")


@dataclass(frozen=True)
class TaskSafety:
    """What one learned task may do (see the module table)."""

    attack_blocks: tuple[str, ...] = ()  # fnmatch patterns on the F3 targeted block id; () = never attack
    allow_use: bool = False
    allow_inventory: bool = False
    allow_swap_offhand: bool = False
    allow_hotbar: bool = True
    allow_sprint: bool = True
    protected_entities: tuple[str, ...] = PROTECTED_ENTITIES
    hostile_entities: tuple[str, ...] = HOSTILE_ENTITIES
    crosshair_cone_deg: float = 15.0  # an entity this close to the crosshair could take the hit
    attack_drift_deg: float = 2.5  # within a chunk, attack is dropped once the camera has turned this far since the checked capture
    overworld_only: bool = True

    def attack_allowed_on(self, block_id: str | None) -> bool:
        if block_id is None:
            return False
        return any(fnmatch.fnmatchcase(block_id, p) for p in self.attack_blocks)


class TaskActionFilter:
    """``ActionFilter`` for one task: ``filter(action, snap) -> narrowed action``."""

    def __init__(self, mc: MotorContext, safety: TaskSafety) -> None:
        self.mc = mc
        self.safety = safety
        self.vetoes: Counter[str] = Counter()

    def _veto(self, what: str) -> None:
        self.vetoes[what] += 1

    def _entity_near_crosshair(self, snap: Snapshot, prefixes: tuple[str, ...], reach: float) -> bool:
        cone = self.safety.crosshair_cone_deg
        for d in snap.detections or ():
            if not any(d.cls.startswith(p) for p in prefixes):
                continue
            if d.distance_est is not None and d.distance_est > reach:
                continue
            if d.yaw_offset_deg is None or d.pitch_offset_deg is None or (abs(d.yaw_offset_deg) <= cone and abs(d.pitch_offset_deg) <= cone):
                return True
        return False

    def __call__(self, a: PolicyAction, snap: Snapshot) -> PolicyAction:
        return self.apply(a, snap)

    def apply(self, a: PolicyAction, snap: Snapshot) -> PolicyAction:
        s = self.safety
        upd: dict[str, object] = {}
        k: dict[str, bool] = {}
        if a.drop:
            self._veto("drop")
            upd["drop"] = False
        if a.inventory and not s.allow_inventory:
            self._veto("inventory")
            upd["inventory"] = False
        if a.swap_offhand and not s.allow_swap_offhand:
            self._veto("swap_offhand")
            upd["swap_offhand"] = False
        if a.hotbar is not None and not s.allow_hotbar:
            self._veto("hotbar")
            upd["hotbar"] = None
        if a.cursor_px is not None:
            self._veto("cursor")
            upd["cursor_px"] = None
        keys = a.keys
        if keys.use and not s.allow_use:
            self._veto("use")
            k["use"] = False
        if keys.sprint and not s.allow_sprint:
            self._veto("sprint")
            k["sprint"] = False
        if keys.attack:
            reach = self.mc.facts.entity_reach + 1.0
            tb_id = snap.targeted_block_id
            if snap.f3 is None or snap.targeted_block is None:
                self._veto("attack_no_target_block")
                k["attack"] = False
            elif snap.position is None or distance_to_block(self.mc.eye(snap.position), snap.targeted_block) > self.mc.facts.block_reach:
                # the 1.16 F3 "Targeted Block" ray is 20 blocks long: a log in view is not a log in reach,
                # and an attack with nothing in reach swings at whatever entity is in front
                self._veto("attack_target_out_of_reach")
                k["attack"] = False
            elif not s.attack_allowed_on(tb_id):
                self._veto("attack_block_not_allowed")
                k["attack"] = False
            elif self._entity_near_crosshair(snap, s.protected_entities + s.hostile_entities, reach):
                self._veto("attack_entity_near_crosshair")
                k["attack"] = False
        if (a.d_yaw or a.d_pitch) and snap.detections:
            cone = self.mc.config.enderman_look_cone_deg
            for d in snap.detections:
                if not d.cls.startswith("entity.minecraft.enderman") or d.yaw_offset_deg is None or d.pitch_offset_deg is None:
                    continue
                if abs(d.yaw_offset_deg - a.d_yaw) <= cone and abs(d.pitch_offset_deg - a.d_pitch) <= cone:
                    self._veto("camera_toward_enderman")
                    upd["camera"] = (0.0, 0.0)
                    break
        if k:
            upd["keys"] = keys.model_copy(update=k)
        return a.model_copy(update=upd) if upd else a

    def guard_chunk(self, acts: list[PolicyAction]) -> list[PolicyAction]:
        """Per-tick actions of one decision, all checked against the same capture: the attack
        check only holds for the view it was made on. A tick turns the camera before it sets the
        keys, so once the summed turn since the capture exceeds ``attack_drift_deg`` the attack
        is dropped for the rest of the chunk (the next decision checks the new view)."""
        out: list[PolicyAction] = []
        yaw = pitch = 0.0
        moved = False
        for a in acts:
            yaw += a.d_yaw
            pitch += a.d_pitch
            moved = moved or math.hypot(yaw, pitch) > self.safety.attack_drift_deg
            if moved and a.keys.attack:
                self._veto("attack_view_moved")
                a = a.model_copy(update={"keys": a.keys.model_copy(update={"attack": False})})
            out.append(a)
        return out


@dataclass(frozen=True)
class AbortConfig:
    max_health_loss: float = 2.0  # health points (one heart) lost since the start
    min_health: float = 12.0
    max_fall_blocks: float = 3.5  # feet Y drop between two consecutive readings
    lava_radius: float = 3.0
    hostile_radius: float = 8.0
    allowed_screens: tuple[ScreenType, ...] = (ScreenType.IN_GAME, ScreenType.PAUSE_MENU, ScreenType.PAUSE_F3ESC)


class AbortWatch:
    """Early stop conditions for a learned task (checked on every reading)."""

    def __init__(self, start: Snapshot, safety: TaskSafety, cfg: AbortConfig | None = None) -> None:
        self.cfg = cfg or AbortConfig()
        self.safety = safety
        self.start_health = start.health
        self.last_y = start.position.y if start.position is not None else None

    def check(self, snap: Snapshot) -> tuple[str, str] | None:
        c = self.cfg
        if snap.dead:
            return reason("aborted_screen"), "the player died"
        st = snap.screen_type
        if st is not None and st not in c.allowed_screens:
            return reason("aborted_screen"), f"screen {st.value} opened"
        dim = snap.dimension
        if self.safety.overworld_only and dim is not None and dim is not Dimension.OVERWORLD:
            return reason("wrong_dimension"), f"dimension {dim.value}"
        h = snap.health
        if h is not None:
            if self.start_health is not None and self.start_health - h >= c.max_health_loss:
                return reason("aborted_damage"), f"health {self.start_health:g} -> {h:g}"
            if h < c.min_health:
                return reason("aborted_damage"), f"health {h:g} below {c.min_health:g}"
        pos = snap.position
        if pos is not None:
            if self.last_y is not None and self.last_y - pos.y > c.max_fall_blocks:
                return reason("aborted_hazard"), f"fell {self.last_y - pos.y:.1f} blocks"
            self.last_y = pos.y
        for hz in snap.hazards or ():
            if hz.kind is HazardKind.FIRE and (hz.distance_est is None or hz.distance_est <= 1.0):
                return reason("aborted_hazard"), "fire"
            if hz.kind is HazardKind.LAVA and hz.distance_est is not None and hz.distance_est <= c.lava_radius:
                return reason("aborted_hazard"), f"lava {hz.distance_est:.1f} blocks away"
        for d in snap.detections or ():
            if any(d.cls.startswith(p) for p in self.safety.hostile_entities) and d.distance_est is not None and d.distance_est <= c.hostile_radius:
                return reason("aborted_hostile"), f"{d.cls} at {d.distance_est:.1f} blocks"
        return None
