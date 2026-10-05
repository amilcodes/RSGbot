"""rsg.skills.nether (M14): the Nether set pieces.

    from rsg.skills.nether import register
    names = register(skill_registry)          # the fourteen nether.* skills

Skills (every param optional unless noted; forced calls send none):

    nether.arrival               wait in the portal while terrain loads; wall both portal faces (one doorway)
    nether.gold_boots            gold boots on before any piglin (ingots, blocks, nuggets, ore away from piglins)
    nether.structure_search      ++ quadrant first: detector look-round, F3 entity counter + FOV-30 sweep, pie chart
    nether.search_step_out       one region (432 blocks) outward along one axis, then probe (fallback)
    nether.travel                fixed-height travel above the lava sea: walk, 2-wide trench, walled sneak-bridges
    nether.bastion_classify      Stables (3 ramparts, leave) / Bridge (bridge piece) / Housing-or-Treasure
    nether.bridge_chalice        the 16-block chalice from a 3-block pillar outside a Bridge
    nether.reachable_gold        Housing/Treasure gold reachable without descending among piglins
    nether.booth_barter          roofed booth with a head-height window; batches; collect wearing gold
    nether.enderman_cell_hunt    2-high roofed cell; provoke from inside (gate exception); swing at the legs
    nether.bank_at_portal        INV-C: pearls, rods, spare potions sealed in at the Nether portal
    nether.fortress_approach     to the bunker site, shield up before any blaze completes its charge
    nether.spawner_bunker        window bunker beside the spawner; peek/hide discipline; 7 rods
    nether.exit_home_portal      back through the original portal

Supporting pieces: :class:`NetherSignals` (the ``nether.blaze_bunker``, ``nether.bastion_type``,
``nether.search_progress`` and ``nether.bastion_gold`` extras), the pure geometry
(:mod:`.geometry`: bunker and cell plans, quadrant probe points, slit aiming), the readers
(:mod:`.reading`: entity counter, pie chart, bastion type, sight timing, piglin groups),
:class:`NetherConfig` and :class:`NetherFacts`.
"""

from __future__ import annotations

from rsg.core.skill import SkillRegistry

from . import reasons  # noqa: F401  (registers the nether.* reason codes)
from .arrival import ARRIVAL
from .barter import BOOTH_BARTER
from .base import NetherRun, NetherSkill
from .bastion import BASTION_CLASSIFY, BRIDGE_CHALICE, REACHABLE_GOLD
from .config import CONFIG_EXTRA_KEY, NetherConfig
from .endermen import ENDERMAN_CELL_HUNT
from .exit import EXIT_HOME_PORTAL
from .facts import NETHER_FACTS_PATH, NetherFacts, load_nether_facts
from .fortress import BANK_AT_PORTAL, FORTRESS_APPROACH, SPAWNER_BUNKER
from .gold import GOLD_BOOTS
from .search import SEARCH_STEP_OUT, STRUCTURE_SEARCH
from .signals import EXTRA_BASTION_GOLD, EXTRA_BASTION_TYPE, EXTRA_BLAZE_BUNKER, EXTRA_SEARCH_PROGRESS, NetherSignals
from .travel import TRAVEL

NETHER_SKILLS: tuple[NetherSkill, ...] = (
    ARRIVAL,
    GOLD_BOOTS,
    STRUCTURE_SEARCH,
    SEARCH_STEP_OUT,
    TRAVEL,
    BASTION_CLASSIFY,
    BRIDGE_CHALICE,
    REACHABLE_GOLD,
    BOOTH_BARTER,
    ENDERMAN_CELL_HUNT,
    BANK_AT_PORTAL,
    FORTRESS_APPROACH,
    SPAWNER_BUNKER,
    EXIT_HOME_PORTAL,
)
NETHER_SKILL_NAMES: tuple[str, ...] = tuple(s.spec.name for s in NETHER_SKILLS)


def get_skill(name: str) -> NetherSkill:
    for s in NETHER_SKILLS:
        if s.spec.name == name:
            return s
    raise KeyError(name)


def register(registry: SkillRegistry) -> list[str]:
    """Register every ``nether.*`` skill. Returns the names registered."""
    for s in NETHER_SKILLS:
        registry.register(s)
    return list(NETHER_SKILL_NAMES)


__all__ = [
    "ARRIVAL",
    "BANK_AT_PORTAL",
    "BASTION_CLASSIFY",
    "BOOTH_BARTER",
    "BRIDGE_CHALICE",
    "CONFIG_EXTRA_KEY",
    "ENDERMAN_CELL_HUNT",
    "EXIT_HOME_PORTAL",
    "EXTRA_BASTION_GOLD",
    "EXTRA_BASTION_TYPE",
    "EXTRA_BLAZE_BUNKER",
    "EXTRA_SEARCH_PROGRESS",
    "FORTRESS_APPROACH",
    "GOLD_BOOTS",
    "NETHER_FACTS_PATH",
    "NETHER_SKILLS",
    "NETHER_SKILL_NAMES",
    "NetherConfig",
    "NetherFacts",
    "NetherRun",
    "NetherSignals",
    "NetherSkill",
    "REACHABLE_GOLD",
    "SEARCH_STEP_OUT",
    "SPAWNER_BUNKER",
    "STRUCTURE_SEARCH",
    "TRAVEL",
    "get_skill",
    "load_nether_facts",
    "register",
]
