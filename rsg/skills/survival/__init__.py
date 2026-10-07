"""rsg.skills.survival (M12): cross-phase survival, banking, respawn and death recovery.

    from rsg.skills.survival import register
    names = register(skill_registry)          # the fifteen survival.* skills

Skills (all accept empty params, as the supervisor's forced actions send none):

    survival.eat                    INV-E: eat to the pre-fight hunger; retreat from a hostile within 3 blocks
    survival.sleep_or_seal_in       dusk fallback: sleep in a placed bed, else seal in
    survival.seal_in                a verified, roofed shelter with a 3x3 interior (INV-F)
    survival.reinforce_shelter      INV-F: widen the current shelter to that box
    survival.seal_and_eat           fortress fallback: seal, eat to full, reopen
    survival.break_line_of_sight    fortress fallback: step behind a wall for at least 1 s
    survival.evade_threat           walk clear of a creeper past its follow range (and watch / seal in)
    survival.set_respawn            INV-D: bed clicked, "Respawn point set" read
    survival.place_spare_kit        INV-D: chest with a spare pickaxe, food, blocks and bed
    survival.bank_objectives        INV-C: pearls and spare potions sealed in at the Nether portal
    survival.bank_or_retrieve       INV-A: irreplaceables carried or sealed beside the respawn point
    survival.death_recovery         corpse run within the despawn window; lava/void: restock
    survival.threat_response        a mob heard (or an unseen hit): check six in paused steps, then
                                    plug / seal / cover / hand on a fight by the threat table
    survival.fight_threat           one fightable mob: full-cooldown axe swings behind the shield
    survival.pillar_fight           several melee mobs: pillar out of reach, swing down or wait

Supporting pieces other modules may use: :class:`Builder` (the placement solver),
:func:`build_box_shelter`, :class:`ShelterTracker` (the ``survival.enclosure`` signal),
:func:`plan_corpse_run` and :class:`DeathPoint`, the item planners in :mod:`.items`, and
:class:`SurvivalConfig`.
"""

from __future__ import annotations

from rsg.core.skill import SkillRegistry

from . import reasons  # noqa: F401  (registers the survival.* reason codes)
from .base import SkillFailure, SurvivalRun, SurvivalSkill
from .beds import SET_RESPAWN
from .builder import Builder
from .chests import BANK_OBJECTIVES, BANK_OR_RETRIEVE, PLACE_SPARE_KIT
from .config import CONFIG_EXTRA_KEY, SurvivalConfig
from .deathplan import CorpseRunPlan, DeathPoint, DespawnClock, classify_cause, plan_corpse_run
from .eat import EAT
from .facts import SurvivalFacts
from .geometry import ChestShell, ShelterPlan, check_enclosure
from .recovery import DEATH_RECOVERY
from .sealing import REINFORCE_SHELTER, SEAL_AND_EAT, SEAL_IN, SLEEP_OR_SEAL_IN
from .shelter import ShelterResult, build_box_shelter, open_shelter
from .sight import BREAK_LINE_OF_SIGHT
from .signals import EXTRA_ENCLOSURE, ShelterTracker
from .checksix import Localisation, LocStatus, ThreatCue, check_six
from .fight import FIGHT_THREAT, PILLAR_FIGHT
from .threat_response import THREAT_RESPONSE
from .threat_table import Act, Plan, Situation, decide
from .threats import EVADE_THREAT

SURVIVAL_SKILLS: tuple[SurvivalSkill, ...] = (
    EAT,
    SLEEP_OR_SEAL_IN,
    SEAL_IN,
    REINFORCE_SHELTER,
    SEAL_AND_EAT,
    BREAK_LINE_OF_SIGHT,
    EVADE_THREAT,
    SET_RESPAWN,
    PLACE_SPARE_KIT,
    BANK_OBJECTIVES,
    BANK_OR_RETRIEVE,
    DEATH_RECOVERY,
    THREAT_RESPONSE,
    FIGHT_THREAT,
    PILLAR_FIGHT,
)
SURVIVAL_SKILL_NAMES: tuple[str, ...] = tuple(s.spec.name for s in SURVIVAL_SKILLS)


def get_skill(name: str) -> SurvivalSkill:
    for s in SURVIVAL_SKILLS:
        if s.spec.name == name:
            return s
    raise KeyError(name)


def register(registry: SkillRegistry) -> list[str]:
    """Register every ``survival.*`` skill. Returns the names registered."""
    for s in SURVIVAL_SKILLS:
        registry.register(s)
    return list(SURVIVAL_SKILL_NAMES)


__all__ = [
    "Act",
    "FIGHT_THREAT",
    "LocStatus",
    "Localisation",
    "PILLAR_FIGHT",
    "Plan",
    "Situation",
    "THREAT_RESPONSE",
    "ThreatCue",
    "check_six",
    "decide",
    "BANK_OBJECTIVES",
    "BANK_OR_RETRIEVE",
    "BREAK_LINE_OF_SIGHT",
    "Builder",
    "CONFIG_EXTRA_KEY",
    "ChestShell",
    "CorpseRunPlan",
    "DEATH_RECOVERY",
    "DeathPoint",
    "DespawnClock",
    "EAT",
    "EVADE_THREAT",
    "EXTRA_ENCLOSURE",
    "PLACE_SPARE_KIT",
    "REINFORCE_SHELTER",
    "SEAL_AND_EAT",
    "SEAL_IN",
    "SET_RESPAWN",
    "SLEEP_OR_SEAL_IN",
    "SURVIVAL_SKILLS",
    "SURVIVAL_SKILL_NAMES",
    "ShelterPlan",
    "ShelterResult",
    "ShelterTracker",
    "SkillFailure",
    "SurvivalConfig",
    "SurvivalFacts",
    "SurvivalRun",
    "SurvivalSkill",
    "build_box_shelter",
    "check_enclosure",
    "classify_cause",
    "get_skill",
    "open_shelter",
    "plan_corpse_run",
    "register",
]
