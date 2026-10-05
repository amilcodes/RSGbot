"""The Overworld decision tree's first branch: what the spawn look saw, and where to start.

Pure functions (unit-tested):

* :func:`classify` maps a detection class to a structure kind (``structure.village`` ->
  village, an iron golem or hay bale -> a village hint, obsidian -> a ruined-portal hint, a
  treasure-map marker -> buried treasure, lava cues -> a lava pool);
* :class:`Sighting` is one estimated structure position with its evidence;
* :func:`merge` folds repeated sightings of the same structure together;
* :func:`rank_starts` orders the starts the playbook allows inside the supervisor's
  2-minute structure box (``ow.structure_box``): each start's chance of 7+ iron comes from fact
  ``loot.iron_7plus`` (buried treasure 0.74, shipwreck 0.61, village with the golem 0.31,
  shipwreck and its treasure 0.97), a village earns a bonus for beds and hay, a ruined portal in
  view gets one cheap look (fact ``loot.ruined_portal``: a lighter 73%), and with nothing in the
  box the route is ``overworld.structureless``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Mapping

from rsg.core.units import Vec3

KIND_BY_CLASS: dict[str, str] = {
    "structure.village": "village",
    "structure.shipwreck": "shipwreck",
    "structure.ruined_portal": "ruined_portal",
    "structure.lava_pool": "lava_pool",
    "structure.buried_treasure": "buried_treasure",
    "structure.desert_pyramid": "desert_temple",
    "map.treasure_marker": "buried_treasure",
    "hazard.lava": "lava_pool",
    "block.minecraft.lava": "lava_pool",
}
HINT_BY_CLASS: dict[str, str] = {
    "entity.minecraft.iron_golem": "village",
    "entity.minecraft.villager": "village",
    "block.minecraft.hay_block": "village",
    "block.minecraft.white_bed": "village",
    "block.minecraft.bell": "village",
    "block.minecraft.obsidian": "ruined_portal",
    "block.minecraft.crying_obsidian": "ruined_portal",
}
SKILL_BY_KIND: dict[str, str] = {
    "village": "overworld.loot_village",
    "shipwreck": "overworld.loot_shipwreck",
    "buried_treasure": "overworld.buried_treasure",
    "ruined_portal": "overworld.ruined_portal_look",
}
ODDS_KEY_BY_KIND: dict[str, str] = {
    "village": "village_weaponsmith_plus_golem",
    "shipwreck": "shipwreck_treasure",
    "buried_treasure": "buried_treasure",
}
STRUCTURE_START_ROUTE = "overworld.structure_start"
STRUCTURELESS_ROUTE = "overworld.structureless"
MERGE_RADIUS = {"village": 48.0, "shipwreck": 24.0, "ruined_portal": 16.0, "lava_pool": 12.0, "buried_treasure": 8.0, "desert_temple": 24.0}


def classify(cls: str) -> tuple[str, bool] | None:
    """(kind, is_hint) for a detection class, None for classes the survey ignores."""
    if cls in KIND_BY_CLASS:
        return KIND_BY_CLASS[cls], False
    for prefix, kind in KIND_BY_CLASS.items():
        if cls.startswith(prefix + "."):
            return kind, False
    if cls in HINT_BY_CLASS:
        return HINT_BY_CLASS[cls], True
    return None


@dataclass
class Sighting:
    """One structure seen from the survey point (position estimated from bearing and distance)."""

    kind: str
    pos: Vec3
    distance: float
    confidence: float
    classes: list[str] = field(default_factory=list)
    hint_only: bool = False
    count: int = 1

    def describe(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "pos": [round(self.pos.x, 1), round(self.pos.y, 1), round(self.pos.z, 1)],
            "distance": round(self.distance, 1),
            "confidence": round(self.confidence, 2),
            "hint_only": self.hint_only,
            "classes": sorted(set(self.classes)),
        }


def merge(sightings: Iterable[Sighting]) -> list[Sighting]:
    """Fold sightings of the same kind closer than the kind's merge radius (confidence-weighted
    position, the best confidence kept; a real detection upgrades a hint)."""
    out: list[Sighting] = []
    for s in sorted(sightings, key=lambda x: -x.confidence):
        r = MERGE_RADIUS.get(s.kind, 16.0)
        for m in out:
            if m.kind == s.kind and m.pos.horizontal_distance(s.pos) <= r:
                w0, w1 = m.confidence * m.count, s.confidence
                tot = w0 + w1 if (w0 + w1) > 0 else 1.0
                m.pos = Vec3((m.pos.x * w0 + s.pos.x * w1) / tot, (m.pos.y * w0 + s.pos.y * w1) / tot, (m.pos.z * w0 + s.pos.z * w1) / tot)
                m.distance = min(m.distance, s.distance)
                m.confidence = max(m.confidence, s.confidence)
                m.classes += s.classes
                m.hint_only = m.hint_only and s.hint_only
                m.count += 1
                break
        else:
            out.append(Sighting(s.kind, s.pos, s.distance, s.confidence, list(s.classes), s.hint_only, s.count))
    return out


@dataclass(frozen=True)
class StartOption:
    """One ranked start of the Overworld phase."""

    skill: str
    kind: str
    pos: tuple[float, float, float] | None
    distance: float | None
    travel_s: float | None
    p_iron7: float | None
    score: float
    reason: str

    def describe(self) -> dict[str, object]:
        return {
            "skill": self.skill,
            "kind": self.kind,
            "pos": None if self.pos is None else [round(v, 1) for v in self.pos],
            "distance": None if self.distance is None else round(self.distance, 1),
            "travel_s": None if self.travel_s is None else round(self.travel_s, 1),
            "p_iron7": self.p_iron7,
            "score": round(self.score, 3),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class TriageResult:
    route: str
    ranked: tuple[StartOption, ...]
    out_of_box: tuple[Sighting, ...]

    @property
    def best(self) -> StartOption | None:
        return self.ranked[0] if self.ranked else None


def rank_starts(
    sightings: Iterable[Sighting],
    *,
    here: Vec3,
    walk_bps: float,
    box_s: float,
    odds: Mapping[str, float],
    lighter_odds: float | None,
    village_bonus: float = 0.15,
    ruined_look_blocks: float = 48.0,
    treasure_known: bool = False,
) -> TriageResult:
    """Rank the structure starts that fit the box.

    ``odds`` is fact ``loot.iron_7plus``; ``walk_bps`` the walking speed (motor facts);
    ``box_s`` the structure box in seconds (``ow.structure_box``); ``treasure_known``: a map is
    held or a treasure record exists (a shipwreck then completes to the combined odds).
    """
    ranked: list[StartOption] = []
    far: list[Sighting] = []
    for s in merge(sightings):
        if s.kind not in SKILL_BY_KIND:
            continue
        d = s.pos.horizontal_distance(here)
        t = d / walk_bps if walk_bps > 0 else math.inf
        if s.kind == "ruined_portal":
            if d > ruined_look_blocks:
                far.append(s)
                continue
            p = None
            score = 0.25 * (lighter_odds or 0.0) - 0.1 * (t / box_s if box_s > 0 else 1.0)
            ranked.append(StartOption(SKILL_BY_KIND[s.kind], s.kind, (s.pos.x, s.pos.y, s.pos.z), d, t, p, score, f"one look: a lighter {lighter_odds or 0:.0%} of the time"))
            continue
        if t > box_s:
            far.append(s)
            continue
        key = ODDS_KEY_BY_KIND[s.kind]
        p = odds.get(key)
        if s.kind == "shipwreck":
            if treasure_known and "shipwreck_and_buried" in odds:
                p = odds["shipwreck_and_buried"]
        base = p if p is not None else 0.0
        bonus = village_bonus if s.kind == "village" else 0.0
        conf = 1.0 if not s.hint_only else 0.5
        score = conf * (base + bonus) - 0.2 * (t / box_s if box_s > 0 else 1.0)
        reason = f"7+ iron {base:.0%}" + (" plus beds and hay" if bonus else "") + (" (hint only)" if s.hint_only else "")
        ranked.append(StartOption(SKILL_BY_KIND[s.kind], s.kind, (s.pos.x, s.pos.y, s.pos.z), d, t, p, score, reason))
    if treasure_known and not any(o.kind == "buried_treasure" for o in ranked):
        p = odds.get("buried_treasure")
        ranked.append(StartOption(SKILL_BY_KIND["buried_treasure"], "buried_treasure", None, None, None, p, (p or 0.0), "treasure map held or recorded"))
    ranked.sort(key=lambda o: -o.score)
    iron_starts = [o for o in ranked if o.kind != "ruined_portal"]
    route = STRUCTURE_START_ROUTE if iron_starts else STRUCTURELESS_ROUTE
    return TriageResult(route=route, ranked=tuple(ranked), out_of_box=tuple(far))


__all__ = [
    "HINT_BY_CLASS",
    "KIND_BY_CLASS",
    "SKILL_BY_KIND",
    "STRUCTURELESS_ROUTE",
    "STRUCTURE_START_ROUTE",
    "Sighting",
    "StartOption",
    "TriageResult",
    "classify",
    "merge",
    "rank_starts",
]
