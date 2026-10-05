"""rsg.skills.endgame (M15): eyes, triangulation, the stronghold, the portal room, the End.

    from rsg.skills.endgame import register
    names = register(skill_registry)          # the twenty endgame.* skills

Skills (every param optional; forced calls from the supervisor send none):

    endgame.craft_eyes              blaze powder and eyes up to 14 (16 when following eyes), screen-verified
    endgame.throw_and_align         throw, align on the hovering eye at FOV 30 (move-pause-check), read F3 yaw
    endgame.triangulate             ~300-block baseline, Bayesian + two-ray solve, third throw within ~150,
                                    a sinking eye at the dig spot before any digging (3-5 throws)
    endgame.follow_eye              fallback: one throw per 200-300 blocks until an eye sinks
    endgame.remeasure_stronghold    fallback of exit.bedrock_no_bricks: climb out by staircase, measure again
    endgame.dig_to_stronghold       chunk-relative (3, 3), two-column staircase, water bucket on the hotbar
    endgame.stronghold_dfs          depth-first room search, depth limit 10, libraries skipped, hidden rooms
    endgame.stronghold_backtrack    fallback of stronghold.branch_depth: back to the last five-way's next exit
    endgame.portal_room             spawner, block in the lava, frames but one, bed, chest, last eye (in order)
    endgame.fill_frames_but_one     INV-B: every frame but one at once
    endgame.end_arrival             F3 at (100, 49, 0), hitboxes on, camera down; walk / bridge / staircase in
    endgame.end_bridge_west         fallback end.gap: sneak-bridge due west along Z = 0 (never pearl)
    endgame.end_staircase_west      fallback end.buried: staircase up the west side to open sky
    endgame.shoot_crystals          32+ arrows or snowballs, from beyond 20 blocks of the fountain
    endgame.caged_crystal           water at the base first, pillar beside the tower, open a bar, shoot
    endgame.first_perch_watch       in the open within 20 blocks of the fountain for the first perch
    endgame.perch_melee             ~5 full-cooldown axe swings to the head per perch; never jump; step out of breath
    endgame.perch_bed               optional (V06): only with obsidian verified between player and pillow
    endgame.exit_portal             after the 200-tick death animation; the credits are the evidence
    endgame.respawn_and_reenter     fallback dragon.death: respawn at the stronghold bed, restock, re-enter

Supporting pieces: :class:`EndgameSignals` and :class:`DragonTracker` (the ``endgame.*``
extras readings the gates and the supervisor read), the pure geometry (:mod:`.geometry`),
:class:`EndgameConfig` and :class:`EndgameFacts`.
"""

from __future__ import annotations

from rsg.core.skill import SkillRegistry

from . import reasons  # noqa: F401  (registers the endgame.* reason codes)
from .arrival import END_ARRIVAL, END_BRIDGE_WEST, END_STAIRCASE_WEST
from .base import EndgameRun, EndgameSkill, SkillFailure
from .config import CONFIG_EXTRA_KEY, EndgameConfig
from .crystals import CAGED_CRYSTAL, SHOOT_CRYSTALS
from .dig import DIG_TO_STRONGHOLD
from .dragon import EXIT_PORTAL, FIRST_PERCH_WATCH, PERCH_BED, PERCH_MELEE
from .events import ENDGAME_EVENTS
from .eyes import CRAFT_EYES, THROW_AND_ALIGN
from .facts import ENDGAME_FACTS_PATH, EndgameFacts, load_endgame_facts
from .portal_room import FILL_FRAMES_BUT_ONE, PORTAL_ROOM
from .reasons import ENDGAME_REASONS, endgame_reason
from .respawn import RESPAWN_AND_REENTER
from .signals import (
    EXTRA_AIM_TARGET,
    EXTRA_BED_COVER,
    EXTRA_CRYSTALS_ALIVE,
    EXTRA_DIG,
    EXTRA_DRAGON,
    EXTRA_END_ARRIVAL,
    EXTRA_PILLAR_CLIMB,
    EXTRA_PORTAL_FRAMES,
    EXTRA_STRONGHOLD_SEARCH,
    DragonTracker,
    EndgameSignals,
)
from .stronghold import STRONGHOLD_BACKTRACK, STRONGHOLD_DFS
from .triangulate import FOLLOW_EYE, REMEASURE, TRIANGULATE

ENDGAME_SKILLS: tuple[EndgameSkill, ...] = (
    CRAFT_EYES,
    THROW_AND_ALIGN,
    TRIANGULATE,
    FOLLOW_EYE,
    REMEASURE,
    DIG_TO_STRONGHOLD,
    STRONGHOLD_DFS,
    STRONGHOLD_BACKTRACK,
    PORTAL_ROOM,
    FILL_FRAMES_BUT_ONE,
    END_ARRIVAL,
    END_BRIDGE_WEST,
    END_STAIRCASE_WEST,
    SHOOT_CRYSTALS,
    CAGED_CRYSTAL,
    FIRST_PERCH_WATCH,
    PERCH_MELEE,
    PERCH_BED,
    EXIT_PORTAL,
    RESPAWN_AND_REENTER,
)
ENDGAME_SKILL_NAMES: tuple[str, ...] = tuple(s.spec.name for s in ENDGAME_SKILLS)


def get_skill(name: str) -> EndgameSkill:
    """The registered ``endgame.*`` skill called ``name`` (KeyError otherwise)."""
    for s in ENDGAME_SKILLS:
        if s.spec.name == name:
            return s
    raise KeyError(name)


def register(registry: SkillRegistry) -> list[str]:
    """Register every ``endgame.*`` skill. Returns the names registered."""
    for s in ENDGAME_SKILLS:
        registry.register(s)
    return list(ENDGAME_SKILL_NAMES)


__all__ = [
    "CAGED_CRYSTAL",
    "CONFIG_EXTRA_KEY",
    "CRAFT_EYES",
    "DIG_TO_STRONGHOLD",
    "DragonTracker",
    "END_ARRIVAL",
    "END_BRIDGE_WEST",
    "END_STAIRCASE_WEST",
    "ENDGAME_EVENTS",
    "ENDGAME_FACTS_PATH",
    "ENDGAME_REASONS",
    "ENDGAME_SKILLS",
    "ENDGAME_SKILL_NAMES",
    "EXIT_PORTAL",
    "EXTRA_AIM_TARGET",
    "EXTRA_BED_COVER",
    "EXTRA_CRYSTALS_ALIVE",
    "EXTRA_DIG",
    "EXTRA_DRAGON",
    "EXTRA_END_ARRIVAL",
    "EXTRA_PILLAR_CLIMB",
    "EXTRA_PORTAL_FRAMES",
    "EXTRA_STRONGHOLD_SEARCH",
    "EndgameConfig",
    "EndgameFacts",
    "EndgameRun",
    "EndgameSignals",
    "EndgameSkill",
    "FILL_FRAMES_BUT_ONE",
    "FIRST_PERCH_WATCH",
    "FOLLOW_EYE",
    "PERCH_BED",
    "PERCH_MELEE",
    "PORTAL_ROOM",
    "REMEASURE",
    "RESPAWN_AND_REENTER",
    "SHOOT_CRYSTALS",
    "STRONGHOLD_BACKTRACK",
    "STRONGHOLD_DFS",
    "SkillFailure",
    "THROW_AND_ALIGN",
    "TRIANGULATE",
    "endgame_reason",
    "get_skill",
    "load_endgame_facts",
    "register",
]
