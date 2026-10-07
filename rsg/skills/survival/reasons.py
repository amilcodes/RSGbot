"""Reason codes emitted by the ``survival.*`` skills (registered at import time).

Every non-success outcome of a survival skill carries one of these codes, a ``core.*`` code
or a ``motor.*`` / ``reflex.*`` code passed through from the primitive that stopped it, so the
supervisor's loop detector and the arbiter can tell *why* a survival action ended.
"""

from __future__ import annotations

from rsg.core.outcome import register_reason_codes

SURVIVAL_REASONS: dict[str, str] = {
    # perception and preconditions
    "perception_unknown": "a reading the skill cannot work without was unknown (fail closed)",
    "wrong_dimension": "the skill cannot run in the current dimension",
    "not_needed": "the goal state was already observed; nothing was done",
    "hostile_near": "a hostile stayed within the abort radius",
    "no_threat": "no shooter or threat was visible or audible",
    # food
    "food_exhausted": "the food ran out before the hunger target",
    "no_food": "no food is held: the hotbar and a known inventory show nothing the food table would eat",
    # building and shelters
    "not_enough_blocks": "not enough placeable blocks for the plan",
    "cell_unplaceable": "no visible support face for a planned cell from any allowed standing spot",
    "cell_unknown": "a planned cell could not be classified by looking at it",
    "lava_in_plan": "lava sits in a cell of the plan",
    "shelter_incomplete": "the shelter has an opening or an unverified cell",
    "no_cover": "no position behind a wall was found",
    # beds and respawn
    "no_bed": "no bed in the inventory and none placed",
    "bed_site": "no site for a bed (two free cells on solid floor, free headroom) was found",
    "bed_refused": "the game refused the bed (monsters nearby, too far or obstructed)",
    "respawn_unconfirmed": "the 'Respawn point set' message was not read after clicking the bed",
    "sleep_unverified": "the night did not end after the sleep time",
    "no_respawn_point": "no message-confirmed respawn point is known",
    # chests, kits and banking
    "no_chest": "no chest item to place",
    "chest_site": "no site for a chest with room for its shell was found",
    "chest_unopened": "the chest screen did not open",
    "nothing_to_bank": "no item of the bank set is carried",
    "kit_incomplete": "a spare-kit item was not available",
    "seal_broken": "the chest shell could not be closed again (the chest is not sealed)",
    "bank_unreachable": "the bank chest is not reachable from here",
    "piglins_near": "a piglin is in view within the gold-anger radius: no chest is opened",
    "not_beside_respawn": "the bank site is not beside the active respawn point",
    # death recovery
    "not_dead_point": "no recorded death point to recover from",
    "death_unrecoverable": "the items were destroyed (lava or void) or have despawned",
    "end_death": "End deaths are answered by endgame.respawn_and_reenter",
    "corpse_deadline": "the corpse run cannot reach the items before the despawn margin",
    "travel_failed": "the route to the target could not be walked",
    "portal_failed": "the portal transit did not change the dimension",
    "items_missing": "some dropped items were not recovered",
    "restocked_from_spare_kit": "the dropped items were lost; the spare-kit chest restocked the inventory",
    "respawn_failed": "the respawn button did not bring the player back",
    # threat response and fights
    "threat_unlocalised": "the heard threat could not be found by looking around (and could not be sealed off)",
    "target_refused": "the requested fight target is never fought (neutral, explosive or not meleeable)",
    "fight_aborted": "the fight stopped: health fell below the retreat threshold or a gate condition appeared",
    "threat_unresolved": "sealed or walled off, but the threat was still heard or still hurt the player",
    "no_weapon": "no axe to fight with (never a sword)",
    "plug_failed": "a plug or wall cell could not be placed or was not seen solid",
    "dig_refused": "no digging: a mob that is never hit (an angry piglin) may stand on the crosshair line (heard near, or in view within reach)",
}

register_reason_codes("survival", SURVIVAL_REASONS)


def survival_reason(name: str) -> str:
    """``survival.<name>``, checked against the registered table (typos fail loudly)."""
    if name not in SURVIVAL_REASONS:
        raise KeyError(f"unknown survival reason {name!r}")
    return f"survival.{name}"
