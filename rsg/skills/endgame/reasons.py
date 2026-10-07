"""Reason codes emitted by the ``endgame.*`` skills (registered at import time).

Every non-success outcome of an endgame skill carries one of these codes, a ``core.*``
code, or a ``motor.*`` / ``survival.*`` code passed through from the primitive or the
survival building block that stopped it, so the supervisor's loop detector, the fallback
table (``phases.yaml``) and the arbiter can tell *why* an endgame action ended.
"""

from __future__ import annotations

from rsg.core.outcome import register_reason_codes

ENDGAME_REASONS: dict[str, str] = {
    # perception and preconditions
    "perception_unknown": "a reading the skill cannot work without was unknown (fail closed)",
    "wrong_dimension": "the skill cannot run in the current dimension",
    "not_needed": "the goal state was already observed; nothing was done",
    "missing_items": "an item the skill needs is not carried (or the inventory could not be read)",
    # eyes and measurement
    "eye_not_seen": "the thrown eye was never seen or could not be aligned on",
    "eye_shattered": "the thrown eye shattered (the bearing is kept; the eye is lost)",
    "eye_budget": "the eyes left would not fill the portal after another throw",
    "fov_unchanged": "the alignment FOV could not be set",
    "craft_short": "fewer eyes were crafted than the target",
    "no_estimate": "the throws do not determine a stronghold estimate",
    "estimate_unconfident": "the posterior is not concentrated enough to commit to a dig spot",
    "no_sinking_eye": "no throw sank near the estimate within the throw budget",
    "too_many_throws": "the throw budget of the measurement was spent",
    "travel_failed": "the overland route could not be walked",
    "dig_excluded": "this chunk was already dug to bedrock without stone bricks (excluded from the estimate)",
    # digging and the stronghold
    "bedrock_no_bricks": "bedrock reached without stone bricks (re-measure the stronghold)",
    "dig_blocked": "the staircase dig stopped on something it cannot pass (lava, unreadable cell)",
    "opening_not_stronghold": "the dig opened into a cave, not stone bricks",
    "drop_unsafe": "the drop into an opening is deeper than the safe fall and no water could be placed",
    "not_in_stronghold": "no stone bricks are seen around the player",
    "dfs_exhausted": "every exit within the depth limit was explored without the portal room",
    "dfs_depth_limit": "the branch reached the depth limit; backtrack to the last five-way",
    "room_unreadable": "the room scan returned too few readable rays",
    "no_backtrack": "no recorded room to backtrack to",
    "portal_room_not_found": "the portal room (frames) is not in view",
    # portal room
    "frames_unreadable": "the twelve frames and their eye state could not be read",
    "spawner_not_broken": "the silverfish spawner is still there after breaking",
    "frame_fill_failed": "an eye did not go into the targeted frame",
    "portal_not_active": "the last eye did not light the portal (no portal blocks seen)",
    "base_incomplete": "the bed or the spare chest at the portal room is not confirmed",
    "lava_not_covered": "no block could be placed in the lava under the portal",
    # End arrival
    "not_on_platform": "the player is not at the End arrival platform",
    "arrival_unclassified": "the platform situation (open, gap, overhang, buried) could not be read",
    "bridge_failed": "the bridge west along Z = 0 did not reach the island",
    "staircase_failed": "the staircase up the west side did not reach open sky",
    "not_inside_ring": "the player did not reach the inside of the pillar ring",
    # crystals
    "no_projectiles": "fewer arrows or snowballs than the crystal plan needs",
    "no_bow": "no bow to shoot arrows with",
    "too_close_to_fountain": "shooting position within the fountain exclusion radius",
    "crystal_not_destroyed": "the shot did not destroy the crystal",
    "crystals_remaining": "some crystals are still standing",
    "no_crystal_visible": "no crystal is in view to shoot",
    "caged_setup_failed": "the caged-crystal climb set-up (water at the base, pillar) failed",
    "cage_not_opened": "no iron bar of the cage could be broken",
    # the dragon
    "dragon_unseen": "the dragon is not in view (mode unknown)",
    "not_perched": "the dragon is not perched",
    "crystals_alive": "crystals are still alive (the dragon would heal)",
    "perch_ended": "the dragon took off before the planned hits",
    "no_damage": "the boss bar did not drop after the swings",
    "low_health": "health fell to the retreat threshold; retreated to eat",
    "breath_blocked": "the breath cloud covered every melee stance",
    "first_perch_hidden": "the first perch started while the player was out of the dragon's sight",
    "watch_position": "the watch position (in the open, inside the watch band round the fountain) was not reached or confirmed",
    "watch_timeout": "no perch started within the watch window",
    "bed_cover_unverified": "no obsidian block was verified between the player and the pillow",
    "bed_not_exploded": "the bed did not detonate",
    "dragon_alive": "the dragon is not dead (no death animation seen)",
    "dragon_state_unknown": "no positive evidence of the dragon's death (dragon unseen, boss bar unread)",
    "exit_portal_unseen": "no exit portal blocks were seen in the fountain",
    "credits_unseen": "the credits did not start after entering the exit portal",
    # respawn and re-entry
    "not_dead": "the player is not dead and not in the Overworld after a death",
    "no_portal_room": "no recorded portal room to re-enter from",
    "reentry_failed": "the End portal did not take the player to the End",
}

register_reason_codes("endgame", ENDGAME_REASONS)


def endgame_reason(name: str) -> str:
    """``endgame.<name>``, checked against the registered table (typos fail loudly)."""
    if name not in ENDGAME_REASONS:
        raise KeyError(f"unknown endgame reason {name!r}")
    return f"endgame.{name}"


__all__ = ["ENDGAME_REASONS", "endgame_reason"]
