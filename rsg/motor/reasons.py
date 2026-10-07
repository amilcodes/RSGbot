"""Reason codes emitted by the motor layer (registered at import time).

Three namespaces:

* ``motor.*``  verified primitives (aim, blocks, movement, items, GUI, settings);
* ``reflex.*`` the alarm reflexes of ``rsg/core/data/alarms.yaml``;
* ``policy.*`` the Track B realtime policy runtime.

Every failure a primitive reports carries one of these codes (or a ``core.*`` code), so the
supervisor's loop detector and the arbiter can tell *why* a primitive stopped.
"""

from rsg.core.outcome import register_reason_codes

MOTOR_REASONS: dict[str, str] = {
    # perception preconditions
    "f3_unreadable": "the F3 overlay could not be read (position, facing or targeted block unknown)",
    "hud_unreadable": "the HUD (hotbar, hearts, hunger) could not be read",
    "screen_unreadable": "the open screen could not be classified or read",
    "pause_unconfirmed": "the move-pause-check pause could not be confirmed from the frame",
    "hazards_unreadable": "the hazard channel is unknown, or no view verified the area the action needs, so lava, void and drop margins cannot be checked",
    # aiming
    "aim_not_converged": "the crosshair did not settle within tolerance in the allowed steps",
    "target_not_visible": "the aimed-at detection was not visible any more",
    "eye_not_tracked": "no hovering eye of ender was visible to align on",
    "eye_finished": "the eye dropped or shattered before the alignment converged",
    "sweep_no_signal": "the sweep read no value at any heading",
    "fov_unverified": "the requested field of view could not be confirmed",
    "fov_out_of_range": "the requested field of view is outside the options slider range",
    # refusals (hard-safety rules enforced inside the primitive)
    "refused_underfoot": "refused: the block is under the player's feet",
    "refused_overhead": "refused: the block is directly above the player's head",
    "refused_guarded_block": "refused: breaking or opening it angers piglins (Nether, not allowed by the caller)",
    "refused_bed_dimension": "refused: a bed outside the Overworld (or in an unknown dimension)",
    "refused_flammable_near_lava": "refused: a flammable block within reach of visible lava",
    "refused_sword": "refused: swords are never crafted, selected or used",
    "refused_pumpkin": "refused: a carved pumpkin is never worn",
    "refused_pearl_in_end": "refused: ender pearls are never thrown in the End",
    "refused_enderman_look": "refused: aiming at an enderman outside a roofed cell",
    "refused_over_lava": "refused: open bridging or walking next to visible lava",
    "refused_pillar_dragon_flying": "refused: building up in the End while the dragon flies",
    "refused_unsafe_drop": "refused: a drop deeper than the voluntary-drop limit",
    "refused_lava_bucket": "refused: emptying a lava bucket is only done by the portal skill (gate.portal.water_before_lava)",
    "refused_respawn_anchor": "refused: using a respawn anchor outside the Nether (it explodes)",
    "refused_outside_pillar_ring": "refused: the move leaves the End pillar ring (gate.end.inside_pillar_ring)",
    "refused_pearl": "refused: ender pearls are thrown only by motor.throw / the pearl skills, never by a generic use",
    "below_lava_sea": "refused: the Nether tunnel or staircase would run at or below the lava-sea clearance",
    # blocks
    "out_of_reach": "the target is beyond block reach from the current position",
    "target_occluded": "another block sits between the eye and the target",
    "target_mismatch": "the F3 targeted block is not the intended block",
    "face_not_hit": "the crosshair ray does not hit the intended face",
    "break_timeout": "the block did not break within the allowed hold time",
    "cell_refilled": "the broken cell refilled (falling block or fluid)",
    "unbreakable": "the block cannot be broken with the route's tools",
    "place_cell_occupied": "the placement cell is not empty",
    "place_blocked_by_player": "the placement cell intersects the player's hitbox",
    "place_unverified": "no evidence that the block was placed",
    # items
    "item_missing": "the item is not in the inventory",
    "select_failed": "the item could not be brought to the selected hotbar slot",
    "no_free_hotbar_slot": "no hotbar slot could take the item",
    "use_unverified": "using the item left no observable change",
    "no_food": "no safe food is held",
    "not_hungry": "hunger is already at or above the target",
    "eat_failed": "eating did not raise hunger",
    "throw_failed": "the throw left the held count unchanged",
    # movement
    "lava_exposed": "lava became visible within the lava margin after breaking a block",
    "lava_ahead": "lava within the lava margin ahead",
    "drop_ahead": "a drop deeper than the voluntary-drop limit ahead",
    "water_ahead": "water in the walking corridor ahead (walk_to stops before it unless allow_water)",
    "void_ahead": "a void edge ahead",
    "opening_found": "the dig broke into an air opening (cave, structure)",
    "blocked": "movement is blocked and the primitive may not dig",
    "no_progress": "the position did not change for several steps",
    "overhead_blocked": "a block above the head prevents the climb",
    "no_support": "the next step has no supporting block",
    "fell": "the player fell further than intended",
    "took_damage": "health dropped during the primitive",
    "target_reached_partial": "stopped before the target after some verified progress",
    # GUI and settings
    "screen_not_open": "the required screen is not open",
    "wrong_screen": "a different screen is open",
    "slot_layout_unknown": "no slot layout for this screen",
    "recipe_unknown": "no recipe pattern for the item",
    "missing_ingredients": "the ingredients are not in the visible inventory",
    "craft_failed": "the crafted item count did not increase",
    "smelt_failed": "the furnace output did not appear",
    "transfer_failed": "the container transfer left the counts unchanged",
    "menu_unavailable": "the options menu cannot be reached with the configured pause variant",
    "realtime_no_menu": "menus are not opened in the realtime tier",
    "widget_failed": "a menu widget click was refused or failed",
}

REFLEX_REASONS: dict[str, str] = {
    "no_threat": "no threat was visible or audible when the reflex started",
    "still_threatened": "the threat was still within range when the reflex ended",
    "no_water": "no water bucket is held",
    "water_evaporates": "water cannot be placed in the Nether",
    "no_escape": "no safe direction to move",
    "still_on_fire": "the fire overlay is still visible",
    "no_shield": "no shield in the offhand",
    "no_blocks": "no placeable block is held",
    "still_in_breath": "still inside the dragon-breath cloud",
    "still_low_air": "air did not recover",
    "landed_hurt": "the fall still hurt",
}

POLICY_REASONS: dict[str, str] = {
    "latency_alarm": "end-to-end motor latency exceeded the alarm bound too often",
    "chunk_too_long": "the policy produced an action chunk longer than two ticks",
    "no_frames": "the policy needs frames and the body has no frame source",
    "unverified_goal": "the policy stopped without observable evidence of its goal",
    "policy_done": "the policy reported completion",
    "realtime_only": "the learned policy runs only in the realtime tier (the pause tier uses Track A primitives)",
}

register_reason_codes("motor", MOTOR_REASONS)
register_reason_codes("reflex", REFLEX_REASONS)
register_reason_codes("policy", POLICY_REASONS)


def motor_reason(name: str) -> str:
    """``motor.<name>``, checked against the registered table (typos fail loudly)."""
    if name not in MOTOR_REASONS:
        raise KeyError(f"unknown motor reason {name!r}")
    return f"motor.{name}"


def reflex_reason(name: str) -> str:
    if name not in REFLEX_REASONS:
        raise KeyError(f"unknown reflex reason {name!r}")
    return f"reflex.{name}"


def policy_reason(name: str) -> str:
    if name not in POLICY_REASONS:
        raise KeyError(f"unknown policy reason {name!r}")
    return f"policy.{name}"
