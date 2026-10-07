"""rsg.skills.overworld (M13): the Overworld decision tree.

    from rsg.skills.overworld import register
    names = register(skill_registry)          # the overworld.* skills

Skills (phase card ``overworld_kit``; routes ``overworld.structure_start`` and
``overworld.structureless``):

    overworld.spawn_survey          one look from high ground: structures recorded, starts ranked (triage)
    overworld.loot_village          tools first, the blacksmith chest, beds and hay bales
    overworld.golem_pillar          the gated safe height (V13: 4 until validated) built before the first hit
    overworld.kill_golem            axe at full cooldown from the pillar top (attack_golem: gated), iron picked up
    overworld.loot_shipwreck        treasure (iron), map and supply chests; air watched under water
    overworld.buried_treasure       the map's X, chunk-relative (9, 9) off the F3 Chunk line, dug from the side
    overworld.ruined_portal_look    one look: the chest (lighter, gold) and the obsidian recorded
    overworld.staircase_down        never straight down, to Y 40-50 (or Y <= 10 for cave lava); ores mined
    overworld.craft_kit             the goal-graph kit: recipe book first, manual fallback, stations placed
    overworld.gather                one raw material in view (logs, stone, ores, gravel, hay)
    overworld.enderman_cell_hunt    night pearl fallback from a 2-high roofed cell (look_at_enderman exception)
    overworld.walk_to               walk to a surface (x, z): the continuous gait, no digging (bench W1)

The portal set piece is :mod:`rsg.skills.portal`. Building blocks: :mod:`.triage` (pure decision
tree), :mod:`.common` (verified looking, walking, breaking and looting), :class:`PillarTracker`
(the ``survival.pillar`` signal), :class:`FieldFacts` (game numbers from facts),
:class:`OverworldConfig` / :class:`PortalConfig` (tuning).
"""

from __future__ import annotations

from rsg.core.skill import SkillRegistry

from . import reasons  # noqa: F401  (registers the overworld.* and portal.* reason codes)
from .base import FieldRun, FieldSkill, field_spec
from .config import OVERWORLD_CONFIG_KEY, PORTAL_CONFIG_KEY, OverworldConfig, PortalConfig
from .descend import STAIRCASE_DOWN
from .endermen import ENDERMAN_CELL_HUNT
from .facts import FieldFacts
from .golem import GOLEM_PILLAR, KILL_GOLEM
from .kit import CRAFT_KIT, GATHER
from .route import route_around
from .signals import EXTRA_PILLAR, PillarTracker
from .structures import BURIED_TREASURE, LOOT_SHIPWRECK, RUINED_PORTAL_LOOK
from .survey import SPAWN_SURVEY
from .triage import Sighting, StartOption, TriageResult, rank_starts
from .village import LOOT_VILLAGE
from .walk import WALK_TO

OVERWORLD_SKILLS: tuple[FieldSkill, ...] = (
    SPAWN_SURVEY,
    LOOT_VILLAGE,
    GOLEM_PILLAR,
    KILL_GOLEM,
    LOOT_SHIPWRECK,
    BURIED_TREASURE,
    RUINED_PORTAL_LOOK,
    STAIRCASE_DOWN,
    CRAFT_KIT,
    GATHER,
    ENDERMAN_CELL_HUNT,
    WALK_TO,
)
OVERWORLD_SKILL_NAMES: tuple[str, ...] = tuple(s.spec.name for s in OVERWORLD_SKILLS)


def get_skill(name: str) -> FieldSkill:
    for s in OVERWORLD_SKILLS:
        if s.spec.name == name:
            return s
    raise KeyError(name)


def register(registry: SkillRegistry, *, with_portal: bool = True) -> list[str]:
    """Register every ``overworld.*`` skill (and, by default, the ``portal.*`` set piece)."""
    for s in OVERWORLD_SKILLS:
        registry.register(s)
    names = list(OVERWORLD_SKILL_NAMES)
    if with_portal:
        from rsg.skills.portal import register as register_portal

        names += register_portal(registry)
    return names


__all__ = [
    "BURIED_TREASURE",
    "CRAFT_KIT",
    "ENDERMAN_CELL_HUNT",
    "EXTRA_PILLAR",
    "FieldFacts",
    "FieldRun",
    "FieldSkill",
    "GATHER",
    "GOLEM_PILLAR",
    "KILL_GOLEM",
    "LOOT_SHIPWRECK",
    "LOOT_VILLAGE",
    "OVERWORLD_CONFIG_KEY",
    "OVERWORLD_SKILLS",
    "OVERWORLD_SKILL_NAMES",
    "OverworldConfig",
    "PORTAL_CONFIG_KEY",
    "PillarTracker",
    "PortalConfig",
    "RUINED_PORTAL_LOOK",
    "SPAWN_SURVEY",
    "STAIRCASE_DOWN",
    "Sighting",
    "StartOption",
    "TriageResult",
    "field_spec",
    "get_skill",
    "rank_starts",
    "register",
    "route_around",
]
