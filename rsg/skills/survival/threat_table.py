"""The threat-response decision table: a pure function from what was heard, seen and probed to a plan.

Rows are tried in order; the first whose conditions hold decides (docs/modules/skills_survival.md
has the table with the evidence each branch collects). The table never fights when anything it
needs is unknown: unknown detections, unknown health, unknown hazards around the player all lead
to sealing or plugging. Subtitle absence counts only from an OK subtitle reading.

======  ===============================================================================  =====================
row     when                                                                             act
======  ===============================================================================  =====================
T0      F3 unknown                                                                       HOLD (shield, sneak)
T1      creeper hissing, or seen within the fuse-cancel distance                         CREEPER
T2      enderman provoked                                                                ENDERMAN
T3s     every cue a bare hit (no class, no subtitle) at least ``threat_stale_hit_s`` old,  NOTHING
        no health lost since and no hostile line on an OK subtitle reading (a re-offered cue)
T3      forced seal; health unknown; detections unknown and the threat not localised     SEAL
        (but a heard piglin, zombified piglin or hoglin goes on to its own no-fight row)
T4      health below the retreat threshold, or contact with two or more                  BREAK_CONTACT_SEAL
        (one exception: a single fightable mob already on top of the player, a shield held,
        health at least ``close_fight_min_health``: fought behind the shield, since walking
        away only gives it free hits; the fight aborts below that floor)
T5      lava or an edge near (or the hazard channel unknown) and a melee / contact threat HAZARD_WALL
T6      piglin angry                                                                     PIGLIN
T7      zombified piglin angry                                                           ZOMBIFIED_PIGLIN
T8      hoglin or zoglin                                                                 HOGLIN
T9      wither skeleton                                                                  WITHER_SKELETON
T10     witch                                                                            WITCH
T11     skeleton, stray, trident drowned                                                 SHOOTER (cover)
T12     1-wide tunnel, threat along the axis, plug cells free                            TUNNEL_PLUG
T13     one fightable melee mob, health, axe and shield, Easy, detections known,         FIGHT (follow-up)
        localised (a silverfish only with an axe that kills it in one blow)
T14     several melee mobs (no spider), Overworld, Easy, blocks for a pillar              PILLAR_FIGHT (follow-up)
T15     detections known, every direction the cues allow looked at and clear, no damage  NOTHING (heard through walls)
T16     anything else                                                                    SEAL
======  ===============================================================================  =====================
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from rsg.core.units import Dimension, wrap_degrees

from .checksix import LocStatus
from .terrain import TerrainKind

FIGHTABLE_MELEE: frozenset[str] = frozenset({"zombie", "husk", "zombie_villager", "drowned", "spider", "silverfish"})
"""Classes a single full-cooldown axe fight may take on (behind the shield) when every condition holds.
Slimes and magma cubes are not: they split on death (a "kill" is the split, and the quiet window would
cover the new cubes) and a large magma cube has 12 armour points; the research's answer is a wall or a
pocket. A silverfish only with an axe that kills it in one blow (a survivor wakes the others)."""
ONE_BLOW_CLASSES: frozenset[str] = frozenset({"silverfish"})
PILLAR_MELEE: frozenset[str] = frozenset({"zombie", "husk", "zombie_villager", "drowned"})
"""Melee classes a pillar defeats (spiders climb; piglins are never hit)."""
SHOOTERS: frozenset[str] = frozenset({"skeleton", "stray"})
CONTACT_CLASSES: frozenset[str] = frozenset({"magma_cube", "slime"})
"""Mobs that hurt by touching (and jump): fought only well clear of lava and edges."""
REFUSED_TARGETS: frozenset[str] = frozenset({"piglin", "zombified_piglin", "wither_skeleton", "creeper", "enderman", "hoglin", "zoglin", "witch", "ghast", "blaze", "iron_golem"})
"""Never a fight target for ``survival.fight_threat`` (``survival.target_refused``)."""

BLIND_OWN_ROWS: frozenset[str] = frozenset({"piglin", "zombified_piglin", "hoglin", "zoglin"})
"""Classes heard (an angry snort, a growl) whose own rows never fight and need no detection: with the
detections unknown they go to T4-T8 (gold on, plug, fungus, pillar, the shield), not the generic T3 seal,
which builds a box beside an angry mob and takes its hits."""

FIGHT_SKILL = "survival.fight_threat"
PILLAR_SKILL = "survival.pillar_fight"
THREAT_SKILL = "survival.threat_response"


class Act(StrEnum):
    HOLD = "hold"
    CREEPER = "creeper"
    ENDERMAN = "enderman"
    SEAL = "seal"
    BREAK_CONTACT_SEAL = "break_contact_seal"
    HAZARD_WALL = "hazard_wall"
    PIGLIN = "piglin"
    ZOMBIFIED_PIGLIN = "zombified_piglin"
    HOGLIN = "hoglin"
    WITHER_SKELETON = "wither_skeleton"
    WITCH = "witch"
    SHOOTER = "shooter"
    TUNNEL_PLUG = "tunnel_plug"
    FIGHT = "fight"
    PILLAR_FIGHT = "pillar_fight"
    NOTHING = "nothing"


@dataclass(frozen=True)
class Situation:
    """Everything the table reads (built by :mod:`.threat_response` from perception and probes)."""

    f3_known: bool = True
    mob_class: str | None = None
    threat_kind: str | None = None
    severity: str | None = None
    loc: LocStatus = LocStatus.UNLOCALISED
    bearing: float | None = None
    distance: float | None = None
    count: int = 0
    engaged: int = 0
    contact: bool = False
    health: float | None = None
    hunger: int | None = None
    dimension: Dimension | None = None
    night: bool | None = None
    terrain: TerrainKind = TerrainKind.UNKNOWN
    axis_yaw: float | None = None
    near_lava: bool | None = None
    edge: bool | None = None
    detections_known: bool = False
    has_shield: bool = False
    has_axe: bool = False
    blocks: int = 0
    food: int = 0
    fire_res: bool = False
    fire_res_active: bool = False
    gold_worn: bool | None = None
    gold_held: bool = False
    warped_fungus: bool = False
    easy: bool | None = None  # the run's difficulty is known to be Easy (fight damage budgets assume it); None: unknown
    axe_damage: float | None = None  # attack damage of the best axe held
    one_blow_hp: float = 8.0  # health of a one-blow class (silverfish, fact)
    cleared_all: bool = False  # the look-around saw every direction the cues allow, all clear
    stale_hit: bool = False  # every cue a bare hit, old, nothing lost or heard since (see T3s)
    creeper_hissing: bool = False
    creeper_distance: float | None = None
    enderman_provoked: bool = False
    forbid_fight: bool = False
    force_seal: bool = False
    # thresholds (risk policy and facts)
    retreat_hp: float = 10.0
    max_engaged: int = 1
    pre_fight_hunger: int = 18
    creeper_cancel_blocks: float = 7.0
    plug_min_gap: float = 2.5
    pillar_blocks: int = 3

    @property
    def hazardous(self) -> bool:
        return self.near_lava is not False or self.edge is not False

    @property
    def on_axis(self) -> bool:
        if self.axis_yaw is None or self.bearing is None:
            return False
        return any(abs(wrap_degrees(self.bearing - a)) <= 45.0 for a in (self.axis_yaw, self.axis_yaw + 180.0))


@dataclass(frozen=True)
class Plan:
    row: str
    act: Act
    why: str
    follow_up: tuple[str, dict[str, Any]] | None = None
    fallback: tuple[str, dict[str, Any]] | None = None
    forbid_fight: bool = False
    params: dict[str, Any] = field(default_factory=dict)


def fight_allowed(s: Situation) -> bool:
    """The class may be fought here at all (count, health and localisation are the caller's): a
    fightable class, an axe and a shield, known detections, Easy, no hazard near, and a one-blow
    class only with an axe that kills it in one blow."""
    cls = s.mob_class
    if cls not in FIGHTABLE_MELEE or s.forbid_fight or not s.has_axe or not s.has_shield:
        return False
    if not s.detections_known or s.easy is not True or s.hazardous:
        return False
    if cls in ONE_BLOW_CLASSES and (s.axe_damage is None or s.axe_damage < s.one_blow_hp):
        return False
    return True


def _seal_fallback() -> tuple[str, dict[str, Any]]:
    return (THREAT_SKILL, {"forbid_fight": True, "force_seal": True})


def decide(s: Situation) -> Plan:
    """The first matching row of the table (see the module docstring)."""
    cls = s.mob_class
    if not s.f3_known:
        return Plan("T0", Act.HOLD, "F3 unreadable: do not move; sneak and shield toward the cue")
    if s.creeper_hissing or cls == "creeper" or (s.creeper_distance is not None and s.creeper_distance <= s.creeper_cancel_blocks):
        return Plan("T1", Act.CREEPER, "creeper: break its line of sight in a tunnel, else walk past the fuse-cancel distance")
    if s.enderman_provoked or cls == "enderman":
        return Plan("T2", Act.ENDERMAN, "provoked enderman: water at the feet or a 2-high roof")
    if s.force_seal:
        return Plan("T3", Act.SEAL, "forced seal (fallback of a blocked or aborted fight)", forbid_fight=True)
    if s.stale_hit and cls is None and s.health is not None:
        # I1 (live, 2026-10-07): one hit cue (a fall) re-offered after each 120 s response timed out, three times
        return Plan("T3s", Act.NOTHING, "a re-offered bare hit: nothing lost or heard since; no threat now")
    if s.health is None:
        return Plan("T3", Act.SEAL, "health unknown: fail safe", forbid_fight=True)
    if not s.detections_known and s.loc is not LocStatus.LOCALISED and cls not in BLIND_OWN_ROWS:
        return Plan("T3", Act.SEAL, "detections unknown and the threat not localised: unknown is never clear", forbid_fight=True)
    if s.health < s.retreat_hp or (s.contact and max(s.count, s.engaged) >= 2):
        return Plan("T4", Act.BREAK_CONTACT_SEAL, f"health {s.health:g} below {s.retreat_hp:g} or contact with {max(s.count, s.engaged)}: break contact and seal, eat", forbid_fight=True)
    hazard_classes = FIGHTABLE_MELEE | PILLAR_MELEE | {"magma_cube", "slime", "hoglin", "zoglin", None}
    if s.hazardous and cls in hazard_classes and s.terrain is not TerrainKind.TUNNEL_1W:
        return Plan("T5", Act.HAZARD_WALL, "lava or an edge near (or unknown): never fight here; wall toward it and step away", forbid_fight=True)
    if cls == "piglin":
        return Plan("T6", Act.PIGLIN, "angry piglin: gold armour on, never hit it, wall off and wait the anger out", forbid_fight=True)
    if cls == "zombified_piglin":
        return Plan("T7", Act.ZOMBIFIED_PIGLIN, "angry zombified piglin: never hit back, seal and wait out the forgiveness window", forbid_fight=True)
    if cls in ("hoglin", "zoglin"):
        return Plan("T8", Act.HOGLIN, "hoglin: never melee on the ground; tunnel, warped fungus or a pillar", forbid_fight=True)
    if cls == "wither_skeleton":
        return Plan("T9", Act.WITHER_SKELETON, "wither skeleton: never melee; a 2-high space excludes it, plug toward it", forbid_fight=True)
    if cls == "witch":
        return Plan("T10", Act.WITCH, "witch: potions cannot be blocked; break line of sight or plug", forbid_fight=True)
    shooter = cls in SHOOTERS or (cls == "drowned" and s.threat_kind == "ranged")
    if shooter:
        # cover, never a chase: a shielded approach leaves the cover and gives it line of sight again
        return Plan("T11", Act.SHOOTER, "shooter: break line of sight (a wall toward it, or step behind cover)", forbid_fight=True)
    if s.terrain is TerrainKind.TUNNEL_1W and s.on_axis and (
        (s.distance is not None and s.distance >= s.plug_min_gap) or (s.distance is None and not s.contact)
    ):
        return Plan("T12", Act.TUNNEL_PLUG, "1-wide tunnel, threat along the axis: two-layer plug toward it keeps a wall at the back")
    fightable = (
        fight_allowed(s)
        and s.loc is LocStatus.LOCALISED
        and s.health >= s.retreat_hp
        and max(s.count, s.engaged) <= s.max_engaged
    )
    if fightable:
        assert cls is not None
        follow = (FIGHT_SKILL, {"target_cls": cls, "bearing": s.bearing, "distance": s.distance, "approach": "hold"})
        return Plan("T13", Act.FIGHT, f"one {cls}: full-cooldown axe swings behind the shield", follow_up=follow, fallback=_seal_fallback())
    pillarable = (
        cls in PILLAR_MELEE
        and not s.forbid_fight
        and s.easy is True
        and max(s.count, s.engaged) > s.max_engaged
        and s.dimension is Dimension.OVERWORLD
        and s.health >= s.retreat_hp
        and s.blocks >= s.pillar_blocks
        and s.detections_known
        and not s.hazardous
    )
    if pillarable:
        follow = (PILLAR_SKILL, {"swing": s.has_axe})
        return Plan("T14", Act.PILLAR_FIGHT, f"{max(s.count, s.engaged)} melee mobs: pillar out of reach and swing down", follow_up=follow, fallback=_seal_fallback())
    if s.detections_known and s.cleared_all and s.loc is LocStatus.UNLOCALISED and not s.contact and s.count == 0:
        return Plan("T15", Act.NOTHING, "nothing in view in any direction and no damage: heard through the walls")
    return Plan("T16", Act.SEAL, "no safer branch: seal in (or plug in a tunnel), eat and listen", forbid_fight=True)


__all__ = ["Act", "CONTACT_CLASSES", "FIGHTABLE_MELEE", "ONE_BLOW_CLASSES", "PILLAR_MELEE", "Plan", "REFUSED_TARGETS", "SHOOTERS", "Situation", "decide", "fight_allowed"]
