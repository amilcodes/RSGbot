"""Reason codes emitted by the ``nether.*`` skills (registered at import time).

Every non-success outcome of a Nether skill carries one of these codes, a ``core.*`` code, a
``survival.*`` code from a shared building block (the placement solver, the bank chest) or a
``motor.*`` / ``reflex.*`` code passed through from the primitive that stopped it.
"""

from __future__ import annotations

from rsg.core.outcome import register_reason_codes

NETHER_REASONS: dict[str, str] = {
    # perception and preconditions
    "wrong_dimension": "the skill runs only in the Nether (F3 dimension)",
    "perception_unknown": "a reading the skill cannot work without was unknown (fail closed)",
    "not_needed": "the goal state was already observed; nothing was done",
    "no_gold_armour": "no gold armour piece is verified worn (piglins would attack)",
    "piglin_near": "a piglin is in view within the gold-anger radius; gold or chests are not touched",
    "piglins_angered": "a piglin turned hostile (aggro seen); the action stopped",
    "too_few_piglins": "fewer adult piglins than the booth needs were seen near the site",
    # arrival and portal
    "not_in_portal": "the player is not standing in a lit Nether portal",
    "portal_unwalled": "the portal faces could not be closed with blast-resistant blocks",
    # gold and crafting
    "not_enough_gold": "not enough gold (ingots, blocks, nuggets or reachable ore) for the item",
    "no_crafting_table": "a 3x3 recipe needs a crafting table and none is carried or craftable",
    "equip_failed": "the armour piece did not show in the armour slot after equipping",
    "gold_exhausted": "the gold ran out before the pearl target",
    # search and travel
    "no_structure_signal": "no bastion or fortress signal at this probe point",
    "quadrants_exhausted": "the inner quadrants were searched without a structure bearing",
    "travel_blocked": "the tunnel / bridge route could not be continued",
    "lava_sea_level": "the travel height would be at or below the lava-sea clearance",
    # bastions
    "no_bastion_in_view": "no bastion was seen from here or along the recorded bearing",
    "bastion_type_unknown": "the bastion type could not be decided from outside",
    "stables": "the bastion is a Stables; it is left (gate.bastion.stables_skip)",
    "not_a_bridge": "the chalice route needs a Bridge bastion",
    "no_reachable_gold": "no gold block is reachable without descending among piglins",
    # booth barter
    "booth_site": "no booth site (solid floor, room for the cell) was found",
    "booth_incomplete": "the booth cell could not be closed (roof, walls or window)",
    "barter_stalled": "ingots were dropped but no piglin picked them up",
    # endermen
    "not_in_warped_forest": "the enderman hunt runs only where endermen spawn (warped forest)",
    "no_endermen": "no enderman was seen within the budget",
    "cell_incomplete": "the 2-high roofed hunting cell could not be built",
    # fortress
    "no_spawner": "no blaze spawner was located (detection or coordinate book)",
    "bunker_site": "no bunker site outside the spawner's spawn volume was found",
    "bunker_incomplete": "the spawner bunker could not be closed",
    "approach_exposed": "a blaze held line of sight during the approach for too long",
    "rods_short": "fewer blaze rods than the target were collected",
    "shield_broken": "the shield broke during the fight",
    "health_low": "health stayed below the retreat threshold",
    # exit
    "no_home_portal": "no Nether portal linked to the respawn base is recorded",
    "portal_unlit": "the home portal is not lit (no portal blocks seen) and no lighter is carried",
}

register_reason_codes("nether", NETHER_REASONS)


def nether_reason(name: str) -> str:
    """``nether.<name>``, checked against the registered table (typos fail loudly)."""
    if name not in NETHER_REASONS:
        raise KeyError(f"unknown nether reason {name!r}")
    return f"nether.{name}"


__all__ = ["NETHER_REASONS", "nether_reason"]
