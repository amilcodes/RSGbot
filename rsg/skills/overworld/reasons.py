"""Reason codes of the ``overworld.*`` and ``portal.*`` skills (registered at import time).

Every non-success outcome of an M13 skill carries one of these codes, a ``core.*`` code, or a
``motor.*`` / ``survival.*`` code passed through from the primitive or building block that
stopped it, so the supervisor's loop detector and the arbiter can tell *why* an Overworld
action or a portal step ended.
"""

from __future__ import annotations

from rsg.core.outcome import register_reason_codes
from rsg.skills.receipt import register_receipt_codes

OVERWORLD_REASONS: dict[str, str] = {
    # perception and preconditions
    "perception_unknown": "a reading the skill cannot work without stayed unknown (fail closed)",
    "wrong_dimension": "the skill runs only in the Overworld",
    "not_needed": "the goal state was already observed; nothing was done",
    "nothing_seen": "the look found nothing the skill can use",
    "no_target": "the call named no target coordinate (overworld.walk_to)",
    # structures and navigation
    "no_structure": "no record or detection of the structure to visit",
    "unreachable": "the target could not be reached on foot",
    "no_container": "no chest was found at the structure",
    "chest_empty": "the chest held nothing the kit needs",
    "breath_low": "the air supply dropped below the margin under water",
    # buried treasure
    "no_map": "no treasure map is held and no treasure record exists",
    "marker_unseen": "the treasure marker was not visible on the held map",
    "chunk_unknown": "the F3 Chunk line (in-chunk position) could not be read",
    "treasure_not_found": "no chest at the chunk-relative treasure cell",
    # village and golem
    "no_golem": "no iron golem in view",
    "golem_not_idle": "the golem is already angry; no pillar is built under attack",
    "not_on_pillar": "the player is not verified on top of a pillar of the safe height",
    "pillar_too_low": "the pillar is lower than the gated safe golem height",
    "pillar_unsafe": "the stand is not verified safe: a surface beside the pillar within the golem's attack limit, a blocked side, an unreadable cell, or no safe way down",
    "golem_out_of_reach": "swings from the pillar do not reach the golem (V13: drop the golem option)",
    "golem_survived": "the golem was still alive when the swing budget ran out",
    # mining, gathering and descending
    "no_source": "no block of the wanted kind in view or reach",
    "iron_above_range": "iron is only mined at or below the iron ore height range (fact ore.iron_y_range)",
    "descend_stopped": "the staircase stopped (cave opening, lava, unbreakable block)",
    "no_tool": "the tool the block needs is not held",
    "tool_worn": "the only pickaxe is at its wear floor (OverworldConfig.pickaxe_floor_uses) and no replacement can be crafted from what is held",
    # crafting
    "kit_incomplete": "some kit items remain missing (raw materials still to gather)",
    "craft_failed": "a craft or smelt step failed",
    "no_station": "no crafting table or furnace could be placed or opened",
    # endermen
    "not_night": "Overworld endermen are hunted at night only",
    "no_enderman": "no enderman came within reach of the cell",
    "cell_unverified": "the 2-high roofed cell could not be verified",
}

PORTAL_REASONS: dict[str, str] = {
    "perception_unknown": "a reading the set piece cannot work without stayed unknown (fail closed)",
    "wrong_dimension": "the portal set piece runs only in the Overworld",
    "no_lava": "no lava was found within the look and travel box",
    "pool_too_small": "fewer lava sources are reachable than the frame needs",
    "site_spoiled": "the recorded frame site holds a block no held tool can dig (an earlier pour's obsidian)",
    "no_site": "no frame site near the lava passed the probes (flat floor, free plane, solid backs)",
    "site_unknown": "no planned frame site is recorded; run portal.prepare_pool first",
    "no_bucket": "no bucket (empty or filled) is held",
    "no_water": "no water bucket or water source is available for the contact water",
    "water_not_ready": "water was not verified in or beside the target cell (gate.portal.water_before_lava)",
    "water_only_below": "water sits only underneath the target cell (gate.portal.water_before_lava)",
    "scoop_failed": "the bucket did not fill from the aimed fluid",
    "pour_failed": "the bucket did not empty into the aimed cell",
    "cobble_result": "lava hit flowing water",
    "lava_left": "the poured lava did not solidify and was scooped back",
    "recast_exhausted": "a cell stayed wrong after the recast budget",
    "frame_incomplete": "not every frame cell reads obsidian",
    "time_box": "the cast exceeded its time box (fact portal.bucket_cast_order)",
    "water_window": "a contact water source outside the trench stood longer than the window that keeps it from spreading to the reservoir (fact fluid.water_flow_interval_ticks); the water was scooped back and the cast stopped",
    "interior_blocked": "the frame interior holds a block or fluid that stops the portal",
    "no_lighter": "no flint and steel or fire charge is held",
    "not_lit": "the frame did not light (no portal block, detection or ambient sound)",
    "base_incomplete": "the respawn point or the spare-kit chest at the portal is missing",
}

register_reason_codes("overworld", OVERWORLD_REASONS)
register_reason_codes("portal", PORTAL_REASONS)

# Receipt codes of the gathering loops (early-game study R1 / R3 / R4 / R5; docs/STUDY_EARLY_GAME.md section 10.1).
# COUNT_MET, FRUITLESS_ROUTES, BREAK_BUDGET and IGT_CAP are registered by rsg.skills.progress (namespace "progress").
register_receipt_codes(
    "overworld",
    {
        "NO_TARGET_IN_VIEW": ("no block of the wanted kind in view after the scans and explore legs", "walk to where it grows or is exposed (another clearing, a hillside), then re-issue"),
        "NO_STANCE_IN_REACH": ("no stand within reach of the remaining targets (all within 4.5 b of a block were tried or unsafe)", "pillar or dig a step up yourself, or take another target"),
        "DROP_ABANDONED": ("broken blocks' drops were not picked up within the window (on leaves, a ledge out of reach)", "walk onto where the block was broken, or break the leaves under the drop"),
        "DROP_UNCONFIRMED": ("drops were picked up out of the hotbar's sight and no inventory read confirmed them", "read the inventory before relying on the count"),
        "TOOL_WORN": ("the only pickaxe is at its wear floor and no replacement pickaxe can be crafted from what is held", "get the replacement's other materials (sticks / planks from logs) or a spare pickaxe, then re-issue"),
    },
)


def overworld_reason(name: str) -> str:
    """``overworld.<name>``, checked against the registered table (typos fail loudly)."""
    if name not in OVERWORLD_REASONS:
        raise KeyError(f"unknown overworld reason {name!r}")
    return f"overworld.{name}"


def portal_reason(name: str) -> str:
    """``portal.<name>``, checked against the registered table (typos fail loudly)."""
    if name not in PORTAL_REASONS:
        raise KeyError(f"unknown portal reason {name!r}")
    return f"portal.{name}"


__all__ = ["OVERWORLD_REASONS", "PORTAL_REASONS", "overworld_reason", "portal_reason"]
