"""The action shield of the Track B runtime: hard-safety rules applied to every policy action.

A learned policy emits raw keys, camera deltas and hotbar picks. Before :class:`PolicySkill`
forwards an action to the body, :class:`ActionShield` rewrites it against the latest capture
so that the always-on and per-action hard-safety rules hold whatever the policy wants:

=================================  =============================================================
rule (gate tag)                    enforcement
=================================  =============================================================
never select a sword (sword)       a hotbar pick of a slot holding a sword is dropped
break underfoot / overhead,        ``attack`` is dropped when the F3 targeted block is under the
dig straight down                  feet or above the head (or F3 is unreadable)
never hit piglins, never melee     ``attack`` is dropped when a piglin or an end crystal is
crystals                           detected near the crosshair within attack reach
pearls, beds, lava, pumpkins       ``use`` is dropped while the hand holds a pearl, a bed, a lava
(pearl_throw, uses_bed,            bucket, a carved pumpkin or a sword, a flammable block with
place_lava_frame_cell,             lava near (or a column within reach not verified), or while the
wear_pumpkin,                      crosshair is on a bed / anchor / guarded container in reach
place_flammable_near_lava)         (or the hotbar or F3 is unreadable)
camera down while moving in the    while movement keys are held in the End (or an unknown
End (look_horizon_move)            dimension) the pitch is kept at or below the End walk pitch
open lava ahead                    movement keys are dropped when lava, a void or a deep drop
(cross_open_lava_unwalled)         lies along the movement direction
sneak near edges                   sneak is forced (and sprint dropped) near edges, near lava
                                   and whenever the hazard channel is unknown or (a view-limited
                                   pixel reading) the area around the move is not verified
=================================  =============================================================

Every rewrite is counted in :attr:`ActionShield.vetoes` (reported in the skill's stats).
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Final

from rsg.core.body import KeyState
from rsg.core.items import SlotState, is_bed, is_sword
from rsg.core.units import Vec3, wrap_degrees

from ..context import MotorAbort, MotorContext
from ..geometry import overhead_cells, underfoot_cells
from ..primitives.blocks import LAVA_BUCKET, guard_use_target, refuse_flammable_near_lava
from ..primitives.items import CARVED_PUMPKIN, ENDER_PEARL
from ..primitives.move import assess_hazards, end_or_unknown
from ..sense import Snapshot
from .actions import PolicyAction

SHIELDED_TAGS: Final[frozenset[str]] = frozenset(
    {
        "sword",
        "break_block_underfoot",
        "break_block_overhead",
        "dig_down_1x1",
        "attack_piglin",
        "melee_crystal",
        "pearl_throw",
        "uses_bed",
        "place_lava_frame_cell",
        "place_flammable_near_lava",
        "wear_pumpkin",
        "look_horizon_move",
        "cross_open_lava_unwalled",
    }
)
"""Gate tags whose behaviour the shield makes impossible for any policy action."""

POLICY_ACTION_TAGS: Final[tuple[str, ...]] = (
    "attack_dragon",
    "hide",
    "enter_fountain",
    "shelter",
    "jump_near_dragon",
    "jump_attack",
    "stand_on_pillar",
    "climb_pillar",
    "leave_pillar_ring",
    "look_at_enderman",
    "deflect_fireball",
    "approach_piglins",
    "barter",
    "enter_bastion",
    "loot_bastion",
    "enter_treasure_room",
    "open_chest",
    "break_chest",
    "break_gold_block",
    "mine_nether_gold",
    "melee_wither_skeleton",
    "fight_blaze_open",
    "attack_golem",
    "melee",
    "combat",
    "unsneaked_move_near_edge",
    "sprint",
    "lava_adjacent",
    "tunnel_1x2_plain",
    "boat_drop",
    "shelter_1x1",
    "store_irreplaceables",
)
"""Every gate tag a raw keyboard-and-mouse policy can still produce once the shield applies.

This is :class:`~rsg.motor.policy.runtime.PolicySkill`'s default ``gate_tags``. It contains
always-on tags (``shelter_1x1`` everywhere; ``tunnel_1x2_plain`` and ``enter_treasure_room``
in the Nether): composite behaviours no per-action check can rule out, so the default skill
is never offered there. A caller whose policy is scoped to a narrower task passes a reduced
tag set *together with* an ``action_filter`` that enforces the difference."""

ATTACK_PROTECTED: Final[tuple[str, ...]] = ("entity.minecraft.piglin", "entity.minecraft.end_crystal")
"""Detection classes never attacked by a policy (piglins and piglin brutes, end crystals)."""


def _flammable_clear(mc: MotorContext, snap: Snapshot, feet: Vec3 | None) -> bool:
    """No lava within reach and every column there verified (no survey: a policy step never turns the camera itself)."""
    if feet is None:
        return False
    try:
        refuse_flammable_near_lava(mc, snap, "flammable")
    except MotorAbort:
        return False
    return True


class ActionShield:
    """Rewrites policy actions so the hard-safety rules hold (see the module docstring)."""

    def __init__(self, mc: MotorContext) -> None:
        self.mc = mc
        self.vetoes: Counter[str] = Counter()

    def _veto(self, what: str) -> None:
        self.vetoes[what] += 1

    # -- helpers -------------------------------------------------------------------------------------------
    def _held(self, snap: Snapshot, slot: int | None) -> tuple[bool, str | None]:
        """(known, item) of hotbar ``slot`` (``None`` item = verified empty)."""
        hb = snap.hotbar
        if hb is None or slot is None:
            return False, None
        sl = hb[slot]
        if sl.state is SlotState.UNKNOWN:
            return False, None
        return True, (sl.stack.item if sl.stack is not None else None)

    def _protected_near_crosshair(self, snap: Snapshot) -> bool:
        cone = self.mc.config.enderman_look_cone_deg
        reach = self.mc.facts.entity_reach + 1.0
        for d in snap.detections or ():
            if not any(d.cls.startswith(p) for p in ATTACK_PROTECTED):
                continue
            if d.distance_est is not None and d.distance_est > reach:
                continue
            if d.yaw_offset_deg is None or d.pitch_offset_deg is None or (abs(d.yaw_offset_deg) <= cone and abs(d.pitch_offset_deg) <= cone):
                return True
        return False

    @staticmethod
    def _move_yaw(keys: KeyState, yaw: float) -> float | None:
        fx = (1.0 if keys.forward else 0.0) - (1.0 if keys.back else 0.0)
        sx = (1.0 if keys.right else 0.0) - (1.0 if keys.left else 0.0)
        if fx == 0.0 and sx == 0.0:
            return None
        # yaw grows clockwise seen from above (south 0, west 90): strafing right turns the direction by +90
        return wrap_degrees(yaw + math.degrees(math.atan2(sx, fx)))

    # -- the shield ------------------------------------------------------------------------------------------
    def apply(self, snap: Snapshot, a: PolicyAction) -> PolicyAction:
        mc = self.mc
        keys = a.keys
        upd: dict[str, object] = {}
        k: dict[str, bool] = {}
        hotbar = a.hotbar
        if hotbar is not None:
            known, item = self._held(snap, hotbar)
            if not known or (item is not None and is_sword(item)):
                self._veto("hotbar_sword_or_unknown")
                hotbar = None
                upd["hotbar"] = None
        known, held = self._held(snap, hotbar if hotbar is not None else snap.selected_slot)
        f3 = snap.f3
        feet = snap.position
        if keys.attack:
            tb = f3.targeted_block if f3 is not None else None
            w, h = mc.facts.player_width, mc.facts.player_height
            if f3 is None or feet is None:
                self._veto("attack_f3_unknown")
                k["attack"] = False
            elif tb is not None and (tb in underfoot_cells(feet, w) or tb in overhead_cells(feet, w, h)):
                self._veto("attack_underfoot_or_overhead")
                k["attack"] = False
            elif known and held is not None and is_sword(held):
                self._veto("attack_with_sword")
                k["attack"] = False
            elif self._protected_near_crosshair(snap):
                self._veto("attack_protected_entity")
                k["attack"] = False
        if keys.use:
            reason = None
            if not known:
                reason = "use_hand_unknown"
            elif held is not None and (held == ENDER_PEARL or is_bed(held) or held == LAVA_BUCKET or held == CARVED_PUMPKIN or is_sword(held)):
                reason = "use_forbidden_item"
            elif held is not None and mc.facts.is_flammable(held) and not _flammable_clear(mc, snap, feet):
                reason = "use_flammable_near_lava"
            else:
                try:
                    guard_use_target(mc, snap)
                except MotorAbort:
                    reason = "use_dangerous_target"
            if reason is not None:
                self._veto(reason)
                k["use"] = False
        moving = keys.forward or keys.back or keys.left or keys.right or keys.jump
        if moving:
            if f3 is None or feet is None or f3.facing is None:
                self._veto("move_f3_unknown")
                k.update(forward=False, back=False, left=False, right=False, jump=False, sprint=False)
            else:
                facing = f3.facing
                if end_or_unknown(snap):
                    floor = mc.config.end_walk_pitch_deg
                    if facing.pitch + a.d_pitch < floor:
                        self._veto("end_pitch_clamped")
                        upd["camera"] = (a.d_yaw, floor - facing.pitch)
                yaw = self._move_yaw(keys, facing.yaw)
                if yaw is not None:
                    hz = assess_hazards(mc, snap, Vec3(feet.x, feet.y, feet.z), yaw)
                    if hz.lava_ahead or hz.void_ahead is not None or hz.drop_ahead is not None:
                        self._veto("move_toward_hazard")
                        k.update(forward=False, back=False, left=False, right=False, sprint=False)
                    elif hz.near_edge and (not keys.sneak or keys.sprint):
                        self._veto("forced_sneak")
                        k.update(sneak=True, sprint=False)
        if k:
            upd["keys"] = keys.model_copy(update=k)
        return a.model_copy(update=upd) if upd else a
