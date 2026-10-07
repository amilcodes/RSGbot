"""``overworld.spawn_survey``: one look from the nearest high ground, structures recorded.

The look is time-boxed by the risk policy's ``structure_look_max_s``. The camera sweeps the
horizon and slightly below; when nothing usable shows, the player pillars up a few blocks
(never above the voluntary-drop limit, so stepping off costs nothing) and looks again. Every
village, shipwreck, ruined portal, lava pool or treasure-map marker the detector reports is
recorded in the coordinate book with its estimated position, and the triage
(:mod:`rsg.skills.overworld.triage`) ranks the starts that fit the supervisor's 2-minute
structure box (``ow.structure_box``, which the supervisor owns and enforces).
"""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.evidence import EvidenceKind
from rsg.core.knowledge import load_phase_table
from rsg.core.ledger import CoordKind
from rsg.core.observation import HazardKind, ObsChannel, ReadingStatus
from rsg.core.outcome import Outcome
from rsg.core.provenance import Provenance
from rsg.core.skill import RiskClass
from rsg.core.units import Dimension, Facing, Vec3, wrap_degrees
from rsg.core.version import TICKS_PER_SECOND
from rsg.motor.context import F3, HUD
from rsg.motor.reflexes.skills import estimate_position
from rsg.skills.survival.base import SkillFailure

from .base import FieldRun, FieldSkill, field_spec
from .common import held_any
from rsg.motor.sweep import quick_sweep
from .events import SurveyDone
from .signals import STRUCTURE_KINDS
from .triage import HINT_BY_CLASS, KIND_BY_CLASS, Sighting, classify, merge, rank_starts

DETECTIONS = ObsChannel.DETECTIONS
HAZARDS = ObsChannel.HAZARDS
STRUCTURE_BOX_DEADLINE = "ow.structure_box"
SURVEY_PREFIXES: tuple[str, ...] = tuple(sorted(set(KIND_BY_CLASS) | set(HINT_BY_CLASS)))
NAME = "overworld.spawn_survey"


class SurveyParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_s: float | None = Field(None, gt=0.0, le=60.0)
    """Look time box (default: the risk policy's ``structure_look_max_s``)."""
    pillar: bool = True
    box_s: float | None = Field(None, gt=0.0, le=600.0)
    """Structure box for the triage (default: the ``ow.structure_box`` deadline threshold)."""


def structure_box_s() -> float:
    """The supervisor's structure box (phases.yaml ``ow.structure_box``) in seconds."""
    d = load_phase_table().deadline(STRUCTURE_BOX_DEADLINE)
    return float(d.threshold or 0.0) * 60.0


async def _look(run: FieldRun, deadline_tick: int, found: list[Sighting], lava: set[tuple[int, int, int]], blind_yaws: set[int], clear: list[object]) -> tuple[int, int]:
    """One sweep; returns (captures, captures with the detection channel unreadable). The yaw
    sectors of unreadable captures go into ``blind_yaws``; snapshots whose detection reading
    was OK go into ``clear`` (only those can show that nothing was there)."""
    cfg = run.ocfg
    s = await run.snap(F3)
    base = s.facing.yaw if s.facing is not None else 0.0
    steps = max(1, int(round(360.0 / cfg.survey_step_deg)))
    caps = unknown = 0
    facings = [Facing(wrap_degrees(base + k * cfg.survey_step_deg), float(pitch)) for pitch in cfg.survey_pitches for k in range(steps)]
    # the instant sweep (practice mod input + frames): every view turned and grabbed first with the
    # world frozen (TRAINING), detections read afterwards; the closed-loop look per view otherwise
    sw = await quick_sweep(run.mc, facings, channels=(F3, DETECTIONS, HAZARDS), start=s.facing) if s.facing is not None else None
    if sw is not None:
        run.last_facing = None
    views = [(v.commanded.yaw, v.snap) for v in sw.views] if sw is not None else [(f.yaw, None) for f in facings]
    for i, (yaw, s) in enumerate(views):
        if s is None:
            if run.now_tick() >= deadline_tick:
                return caps, unknown
            r = await run.m.aim.look_to(facings[i], tol_deg=3.0, stepping=None)
            if not r.ok and r.reason in ("core.death", "motor.f3_unreadable"):
                run.keep(r)
            s = await run.snap(F3, DETECTIONS)
        caps += 1
        dets = s.detections
        if dets is None:
            unknown += 1
            blind_yaws.add(int(round(yaw)) % 360)
            if cfg.survey_blind_abort_captures and not clear and unknown == caps and caps >= cfg.survey_blind_abort_captures:
                return caps, unknown  # nothing readable yet: fail closed now, not after the whole box
            continue
        if s.reading(DETECTIONS).status is ReadingStatus.OK:
            clear.append(s)
        for d in dets:
            c = classify(d.cls)
            if c is None or d.confidence < cfg.survey_min_confidence * (0.5 if c[1] else 1.0):
                continue
            p = estimate_position(run.mc, s, d)
            if p is None:
                continue
            found.append(Sighting(c[0], p, d.distance_est or 0.0, d.confidence, [d.cls], hint_only=c[1]))
            ev = s.detection_evidence(f"{d.cls} at about {p.x:.0f},{p.y:.0f},{p.z:.0f}")
            run.add_evidence([ev])
        for hz in s.hazards_of(HazardKind.LAVA):
            if hz.position is not None:
                b = hz.position.block()
                lava.add((b.x, b.y, b.z))
    return caps, unknown


def _record(run: FieldRun, s: object, sg: Sighting, lava_cells: list[list[int]]) -> None:
    kind = STRUCTURE_KINDS.get(sg.kind)
    if kind is None:
        return
    attrs: dict[str, object] = {"source": NAME, "confidence": round(sg.confidence, 2), "classes": sorted(set(sg.classes)), "hint_only": sg.hint_only, "estimated": True}
    if kind is CoordKind.LAVA_POOL and lava_cells:
        attrs["cells"] = lava_cells
    # a bearing-and-distance estimate from the detector and the F3 position: CALCULATED, with
    # the detection's own confidence (never claimed as a direct F3 read)
    run.ctx.coords.propose(kind, Dimension.OVERWORLD, sg.pos, confidence=max(0.05, min(1.0, sg.confidence * (0.5 if sg.hint_only else 1.0))), provenance=Provenance.CALCULATED, stamp=s.stamp, proposer=NAME, attrs=attrs)  # type: ignore[attr-defined]


async def _survey(run: FieldRun, p: SurveyParams) -> Outcome:
    await run.require_overworld()
    s, start = await run.feet()
    max_s = p.max_s if p.max_s is not None else run.risk.structure_look_max_s
    t0 = run.now_tick()
    deadline = t0 + int(round(max_s * TICKS_PER_SECOND))
    found: list[Sighting] = []
    lava: set[tuple[int, int, int]] = set()
    blind: set[int] = set()
    clear: list[object] = []
    caps, unknown = await _look(run, deadline, found, lava, blind, clear)
    pillared = 0
    if caps and unknown == caps:
        raise SkillFailure("overworld.perception_unknown", "the detection channel stayed unreadable through the look")
    usable = [x for x in merge(found) if not x.hint_only]
    if not usable and p.pillar and run.ocfg.survey_pillar_blocks > 0 and run.now_tick() < deadline:
        h = min(run.ocfg.survey_pillar_blocks, run.risk.max_voluntary_drop_blocks)
        item = await held_any(run, run.cfg.building_blocks)
        if item is not None and h > 0:
            r = await run.m.move.pillar_up(h, item)
            run.keep(r)
            if r.ok:
                pillared = h
                c2, u2 = await _look(run, deadline, found, lava, blind, clear)
                caps += c2
                unknown += u2
                # step off the pillar (a drop within the voluntary-drop limit: no fall damage)
                s, feet = await run.feet()
                f = s.facing.yaw if s.facing is not None else 0.0
                out = Vec3(feet.x - math.sin(math.radians(f)) * 1.4, feet.y, feet.z + math.cos(math.radians(f)) * 1.4)
                r2 = await run.m.move.walk_to(out, 0.5, sneak=False, allow_jump=False)
                run.keep(r2)
                if not r2.ok and r2.reason in ("core.death", "motor.took_damage", "motor.fell"):
                    raise SkillFailure.from_motor(r2, partial=bool(run.evidence))
            else:
                run.note(f"no survey pillar ({r.reason})")
    merged = merge(found)
    s, here = await run.feet()
    lava_cells = [list(c) for c in sorted(lava)]
    for sg in merged:
        _record(run, s, sg, lava_cells if sg.kind == "lava_pool" else [])
    if lava and not any(sg.kind == "lava_pool" for sg in merged):
        xs = [c[0] for c in lava]
        zs = [c[2] for c in lava]
        ys = [c[1] for c in lava]
        _record(run, s, Sighting("lava_pool", Vec3(sum(xs) / len(xs) + 0.5, float(max(ys)), sum(zs) / len(zs) + 0.5), 0.0, 0.9, ["hazard.lava"]), lava_cells)
    odds = {k: float(v) for k, v in run.ff.mapping("loot.iron_7plus").items()}
    lighter = run.ff.ruined_portal_odds().get("flint_and_steel_or_fire_charge")
    hb = await run.snap(HUD)
    map_held = hb.hotbar_index_of("minecraft:filled_map", any_variant=True) is not None or bool(run.view.inventory.count("minecraft:filled_map", "buried_treasure"))
    tri = rank_starts(
        merged,
        here=here,
        walk_bps=run.ff.speed_bps("walk"),
        box_s=p.box_s if p.box_s is not None else structure_box_s(),
        odds=odds,
        lighter_odds=float(lighter) if lighter is not None else None,
        treasure_known=map_held,
    )
    looked_s = (run.now_tick() - t0) / TICKS_PER_SECOND
    blind_share = unknown / caps if caps else 1.0
    run.publish(SurveyDone(skill=run.name, sightings=[x.describe() for x in merged], ranked=[o.describe() for o in tri.ranked], looked_s=looked_s, pillared=pillared))
    run.data.update({"route": tri.route, "ranked": [o.describe() for o in tri.ranked], "sightings": [x.describe() for x in merged], "out_of_box": [x.describe() for x in tri.out_of_box], "lava_cells": len(lava), "looked_s": looked_s, "blind_yaws": sorted(blind), "blind_share": round(blind_share, 3)})
    if blind_share > run.ocfg.survey_max_blind_share:
        # too much of the horizon unread: what was seen is recorded, but "nothing there" is not claimed
        raise SkillFailure("overworld.perception_unknown", f"{unknown} of {caps} captures had the detection channel unreadable (yaws {sorted(blind)}); {len(merged)} sightings recorded", partial=bool(run.evidence))
    if not run.evidence:
        if not clear:
            raise SkillFailure("overworld.perception_unknown", "no capture had a readable detection channel", partial=False)
        last_clear = clear[-1]
        ev = last_clear.evidence(DETECTIONS, EvidenceKind.DETECTION, "no structure in view")  # type: ignore[attr-defined]
        run.add_evidence([ev])
    best = tri.best
    suffix = f"; unread yaws {sorted(blind)}" if blind else ""
    return run.succeeded(f"route {tri.route}" + (f"; best start {best.skill} ({best.reason})" if best else "; nothing in the structure box") + suffix)


SPAWN_SURVEY = FieldSkill(
    field_spec(NAME, "One look from the nearest high ground: record villages, shipwrecks, ruined portals and lava; rank the starts", SurveyParams, 600, 1200, risk=RiskClass.SAFE, milestones=()),
    _survey,
)

__all__ = ["SPAWN_SURVEY", "SurveyParams", "structure_box_s"]
