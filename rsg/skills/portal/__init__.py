"""rsg.skills.portal (M13): the water-first bucket portal cast set piece.

    from rsg.skills.portal import register
    names = register(skill_registry)          # the five portal.* skills

Skills (route ``portal.surface_lava`` / ``portal.cave_lava`` on the portal phase card):

    portal.find_lava     a surface pool or cave lava (Y <= 10) with ten sources, cells recorded
    portal.prepare_pool  frame site by the lava: trench, non-flammable scaffold, water staged beside B1
    portal.cast          ten obsidian, cell by cell: water first, lava, water back (gated: place_lava_frame_cell)
    portal.light         fire last; the portal block, detection or sound read back; OW_PORTAL recorded
    portal.set_base      respawn point set beside the portal (message read) and a spare-kit chest

Building blocks: :mod:`.frame` (pure frame geometry, cast order, site search),
:mod:`.pool` (lava cells and scoop stands), :mod:`.ops` (verified pours and scoops, the cast
cycle), :class:`FrameCellTracker` (the ``portal.frame_cell`` signal for the gates).
"""

from __future__ import annotations

from rsg.core.skill import SkillRegistry

from ..overworld import reasons  # noqa: F401  (registers the portal.* reason codes)
from ..overworld.base import FieldSkill
from .frame import CastStep, FramePlan, FrameSite, WaterContact, candidate_sites, water_contact
from .ops import CastState, LavaSupply
from .pool import LavaPool, scoop_options
from .signals import EXTRA_FRAME_CELL, FrameCellTracker
from .skills import CAST, FIND_LAVA, LIGHT, PORTAL_SKILLS, PREPARE_POOL, SET_BASE

PORTAL_SKILL_NAMES: tuple[str, ...] = tuple(s.spec.name for s in PORTAL_SKILLS)


def get_skill(name: str) -> FieldSkill:
    for s in PORTAL_SKILLS:
        if s.spec.name == name:
            return s
    raise KeyError(name)


def register(registry: SkillRegistry) -> list[str]:
    """Register every ``portal.*`` skill. Returns the names registered."""
    for s in PORTAL_SKILLS:
        registry.register(s)
    return list(PORTAL_SKILL_NAMES)


__all__ = [
    "CAST",
    "CastState",
    "CastStep",
    "EXTRA_FRAME_CELL",
    "FIND_LAVA",
    "FrameCellTracker",
    "FramePlan",
    "FrameSite",
    "LIGHT",
    "LavaPool",
    "LavaSupply",
    "PORTAL_SKILLS",
    "PORTAL_SKILL_NAMES",
    "PREPARE_POOL",
    "SET_BASE",
    "WaterContact",
    "candidate_sites",
    "get_skill",
    "register",
    "scoop_options",
    "water_contact",
]
