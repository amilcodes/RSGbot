"""Regression tests for the review findings: fail-open paths closed, realistic provenances, robust generator."""

from typing import Any

import pytest

from rsg.core.body import BodyCapabilities, BodyKind
from rsg.core.directive import Directive, ObjectiveSpec
from rsg.core.events import EventBus, MemorySink, OptionSetOffered
from rsg.core.knowledge import FactBase, ValidationResult
from rsg.core.observation import HazardKind, HudState, Reading
from rsg.core.predicates import PredicateSpec
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Vec3
from rsg.gates import GatedOptionGenerator, GatePolicy, GateRegistry, StaticPhaseGuide
from rsg.gates import signals as S
from rsg.gates.options import (
    ANY_SKILL,
    FILTER_CAPABILITIES_ERROR,
    FILTER_EXCLUDED_NAMESPACE,
    FILTER_GENERATOR_ERROR,
    FILTER_GUIDE_ERROR,
    FILTER_NOT_OFFERED,
    FILTER_PRECONDITION_ERROR,
    FILTER_RISK_POLICY_ERROR,
)
from rsg.gates.testing import det, gate_view, hazard, make_spec, skill_registry

CORE = FactBase.load_core()
END = Dimension.END
NETHER = Dimension.NETHER
OW = Dimension.OVERWORLD


@pytest.fixture(scope="module")
def reg() -> GateRegistry:
    return GateRegistry(CORE)


def removed_by(reg: GateRegistry, view: Any, spec: Any) -> list[str]:
    return reg.evaluate(view, None, [spec], publish=False).blocked_by(spec.name)


def rd(value: Any, provenance: Provenance, confidence: float = 1.0) -> Reading[Any]:
    return Reading.ok(value, provenance=provenance, stamp=Stamp(), source="test", confidence=confidence)


# --- mob tracks given as dicts / malformed ------------------------------------------------------------------------

MINE_GOLD = make_spec("nether.mine_gold", tags=["mine_nether_gold", "break_gold_block"])
PIGLIN_GATE = "gate.piglin.no_container_or_gold_near"


def test_dict_form_piglin_track_blocks_gold_breaking(reg):
    tracks = [{"cls": "entity.minecraft.piglin", "distance_est": 5.0, "confidence": 0.95}]
    view = gate_view(dimension=NETHER, detections=[], extras={S.EXTRA_MOB_TRACKS: tracks})
    ok, blockers = reg.allows(view, MINE_GOLD)
    assert not ok and PIGLIN_GATE in blockers


def test_far_dict_track_and_empty_view_allow_gold_breaking(reg):
    tracks = [{"cls": "entity.minecraft.piglin", "distance_est": 40.0, "confidence": 0.95}]
    view = gate_view(dimension=NETHER, detections=[], extras={S.EXTRA_MOB_TRACKS: tracks})
    assert PIGLIN_GATE not in removed_by(reg, view, MINE_GOLD)


@pytest.mark.parametrize("garbage", [[{"cls": 3}], ["piglin"], [None], "not-a-tuple"])
def test_malformed_track_element_keeps_the_gate_closed(reg, garbage):
    view = gate_view(dimension=NETHER, detections=[], extras={S.EXTRA_MOB_TRACKS: garbage})
    assert PIGLIN_GATE in removed_by(reg, view, MINE_GOLD)


def test_malformed_track_does_not_hide_a_valid_danger(reg):
    tracks = [{"cls": 3}, {"cls": "entity.minecraft.wither_skeleton", "distance_est": 30.0, "confidence": 0.9}]
    melee = make_spec("nether.fight_ws", tags=["melee_wither_skeleton"])
    view = gate_view(dimension=NETHER, detections=[], extras={S.EXTRA_MOB_TRACKS: tracks})
    assert "gate.wither_skeleton.no_trades" in removed_by(reg, view, melee)


# --- boat drops: only tested whole heights ------------------------------------------------------------------------

DROP = make_spec("overworld.boat_descent", tags=["boat_drop"])
BOAT = "gate.boat.untested_drop"


def _boat_reg(measured: Any) -> GateRegistry:
    fb = FactBase(
        [CORE.get(i) for i in CORE.ids()],
        overlays=[
            ValidationResult(
                fact_id="boat.fall_immunity_exceptions",
                validation_id="V14",
                status="validated",
                measured_value=measured,
                evidence_refs=("runs/validation/v14.jsonl",),
                date="2026-10-01",
                scenario="test",
            )
        ],
    )
    return GateRegistry(fb)


def _drop(height: float) -> Any:
    return gate_view(dimension=OW, extras={S.EXTRA_BOAT_DROP_PLAN: height})


@pytest.mark.parametrize("height", [75.0, 200.0, 3.0, 4.0, 61.0])
def test_heights_outside_the_v14_range_stay_untested(height):
    assert BOAT in removed_by(_boat_reg([12, 13, 49, 51]), _drop(height), DROP)


@pytest.mark.parametrize("height", [5.0, 20.0, 60.0, 20.05])
def test_tested_whole_heights_open_after_validation(height):
    assert removed_by(_boat_reg([12, 13, 49, 51]), _drop(height), DROP) == []


@pytest.mark.parametrize("height", [12.0, 13.0, 49.0, 51.0, 20.5, 12.4, 11.6])
def test_failing_or_fractional_heights_stay_closed(height):
    assert BOAT in removed_by(_boat_reg([12, 13, 49, 51]), _drop(height), DROP)


def test_overlay_tested_range_narrows_but_never_widens():
    reg = _boat_reg({"failing": [12, 13], "tested": [5, 30]})
    assert removed_by(reg, _drop(20.0), DROP) == []
    assert BOAT in removed_by(reg, _drop(40.0), DROP)  # outside the overlay's tested range
    wide = _boat_reg({"failing": [12, 13], "tested": [1, 300]})
    assert BOAT in removed_by(wide, _drop(100.0), DROP)  # the V14 procedure range still bounds it
    assert BOAT in removed_by(_boat_reg({"failing": [12], "tested": [5]}), _drop(20.0), DROP)  # malformed range
    assert BOAT in removed_by(_boat_reg({"tested": [5, 60]}), _drop(20.0), DROP)  # failing list missing


def test_gate_policy_bounds_are_stricter_only():
    with pytest.raises(ValueError):
        GatePolicy(boat_drop_tested_max_blocks=80.0)
    with pytest.raises(ValueError):
        GatePolicy(boat_drop_tested_min_blocks=3.0)
    with pytest.raises(ValueError):
        GatePolicy(lava_front_half_angle_deg=60.0)
    with pytest.raises(ValueError):
        GatePolicy(bunker_spawner_max_distance_blocks=3.0)
    with pytest.raises(ValueError):
        GatePolicy(bunker_spawner_min_distance_blocks=2.0, bunker_spawner_max_distance_blocks=1.5)


# --- realistic provenances in a RULESET run -----------------------------------------------------------------------

PX = Provenance.PIXEL_OVERLAY
BARTER = make_spec("nether.booth_barter", tags=["barter", "approach_piglins"])
BLAZE = make_spec("nether.blaze_fight", tags=["fight_blaze_open"])
GOLEM = make_spec("overworld.golem_iron", tags=["attack_golem"])
PERCH_BED = make_spec("endgame.perch_bed", tags=["uses_bed", "attack_dragon"], phases=["dragon"])
BUNKER = S.BlazeBunker(in_bunker=True, doorway_width_blocks=1, doorway_height_blocks=2.0, spawner_distance_blocks=1.0)


def rv(**kw: Any) -> Any:
    return gate_view(mode=RunMode.RULESET_PAUSE, provenance=PX, **kw)


def test_ruleset_bed_with_tracker_and_counter_provenances(reg):
    extras = {
        S.EXTRA_DRAGON: rd(S.DragonState(mode=S.DragonMode.PERCHED, perches_completed=1), Provenance.CALCULATED),
        S.EXTRA_CRYSTALS_ALIVE: rd(0, Provenance.CALCULATED),
        S.EXTRA_BED_COVER: rd(S.BedCover(block_id="minecraft:obsidian", between_player_and_pillow=True), PX),
    }
    assert removed_by(reg, rv(dimension=END, phase="dragon", extras=extras), PERCH_BED) == []
    for key, prov in (
        (S.EXTRA_CRYSTALS_ALIVE, Provenance.ASSUMED),
        (S.EXTRA_CRYSTALS_ALIVE, Provenance.DEAD_RECKONED),
        (S.EXTRA_DRAGON, Provenance.LEDGER),  # not an accepted provenance for the tracker state
        (S.EXTRA_BED_COVER, Provenance.CALCULATED),  # the cover must be read off the screen
    ):
        bad = dict(extras)
        bad[key] = rd(extras[key].value, prov)
        assert "gate.bed.outside_overworld" in removed_by(reg, rv(dimension=END, phase="dragon", extras=bad), PERCH_BED), (key, prov)


def test_ruleset_gold_armour_from_ledger_after_the_inventory_closed(reg):
    worn = rd(S.ArmorWorn(items=("minecraft:golden_boots",), complete=False), Provenance.LEDGER)
    assert removed_by(reg, rv(dimension=NETHER, extras={S.EXTRA_ARMOR_WORN: worn}), BARTER) == []
    dr = rd(S.ArmorWorn(items=("minecraft:golden_boots",), complete=False), Provenance.DEAD_RECKONED)
    assert "gate.piglin.gold_before_view" in removed_by(reg, rv(dimension=NETHER, extras={S.EXTRA_ARMOR_WORN: dr}), BARTER)


def test_ruleset_gold_armour_from_milestone_and_hud(reg):
    hud = rd(HudState(armor=1), Provenance.PIXEL_HUD)
    view = rv(dimension=NETHER, hud=hud, reached=[S.MS_GOLD_BOOTS_ON])
    assert removed_by(reg, view, BARTER) == []
    no_armour = rv(dimension=NETHER, hud=rd(HudState(armor=0), Provenance.PIXEL_HUD), reached=[S.MS_GOLD_BOOTS_ON])
    assert "gate.piglin.gold_before_view" in removed_by(reg, no_armour, BARTER)
    unread = rv(dimension=NETHER, hud=rd(HudState(), Provenance.PIXEL_HUD), reached=[S.MS_GOLD_BOOTS_ON])
    assert "gate.piglin.gold_before_view" in removed_by(reg, unread, BARTER)
    # a complete armour read without gold vetoes the milestone path
    iron = rd(S.ArmorWorn(items=("minecraft:iron_helmet",), complete=True), Provenance.LEDGER)
    vetoed = rv(dimension=NETHER, hud=hud, reached=[S.MS_GOLD_BOOTS_ON], extras={S.EXTRA_ARMOR_WORN: iron})
    assert "gate.piglin.gold_before_view" in removed_by(reg, vetoed, BARTER)


def test_ruleset_bunker_and_pillar_from_ledger(reg):
    assert removed_by(reg, rv(dimension=NETHER, extras={S.EXTRA_BLAZE_BUNKER: rd(BUNKER, Provenance.LEDGER)}), BLAZE) == []
    dr = rv(dimension=NETHER, extras={S.EXTRA_BLAZE_BUNKER: rd(BUNKER, Provenance.DEAD_RECKONED)})
    assert "gate.blaze.doorway_only" in removed_by(reg, dr, BLAZE)
    stand = S.PillarStand(standing_on_top=True, height_blocks=4.0, built_before_engagement=True)
    assert removed_by(reg, rv(dimension=OW, extras={S.EXTRA_PILLAR: rd(stand, Provenance.CALCULATED)}), GOLEM) == []
    assumed = rv(dimension=OW, extras={S.EXTRA_PILLAR: rd(stand, Provenance.ASSUMED)})
    assert "gate.golem.pillar_first" in removed_by(reg, assumed, GOLEM)


def test_ruleset_walled_chest_opening_from_ledger_enclosure(reg):
    open_chest = make_spec("nether.loot_chest", tags=["open_chest"])
    piglin = [det("entity.minecraft.piglin", 8.0)]
    enc = S.Enclosure(walled_in=True, roofed=True, interior_height_blocks=2.0)
    walled = rv(dimension=NETHER, detections=piglin, extras={S.EXTRA_ENCLOSURE: rd(enc, Provenance.LEDGER)})
    assert PIGLIN_GATE not in removed_by(reg, walled, open_chest)
    assumed = rv(dimension=NETHER, detections=piglin, extras={S.EXTRA_ENCLOSURE: rd(enc, Provenance.ASSUMED)})
    assert PIGLIN_GATE in removed_by(reg, assumed, open_chest)


def test_derived_evidence_map_covers_every_key_and_never_trusts_predictions():
    assert set(S.DERIVED_EVIDENCE_BY_KEY) == set(S.PAYLOAD_MODELS)
    for provs in S.DERIVED_EVIDENCE_BY_KEY.values():
        assert Provenance.ASSUMED not in provs and Provenance.DEAD_RECKONED not in provs
    assert S.DERIVED_EVIDENCE_BY_KEY[S.EXTRA_BED_COVER] == frozenset()


# --- dragon detections: untagged = mode unknown -------------------------------------------------------------------

ATTACK = make_spec("endgame.axe_head", tags=["attack_dragon"])
STAND = make_spec("endgame.stand_pillar", tags=["stand_on_pillar"])
M05_HITBOXES = [
    det("entity.minecraft.ender_dragon", 6.0, tags=["hitbox_visible", "living"]),
    det("hitbox.dragon.part", 6.0, tags=["hitbox_visible"]),
    det("hitbox.dragon.head", 5.0, tags=["hitbox_visible", "head_hypothesis"]),
]
PERCHED_STATE = S.DragonState(mode=S.DragonMode.PERCHED, distance_blocks=5.0, perches_completed=1)


def test_m05_hitbox_detections_do_not_veto_a_verified_perch(reg):
    view = gate_view(dimension=END, phase="dragon", detections=M05_HITBOXES, extras={S.EXTRA_DRAGON: PERCHED_STATE, S.EXTRA_CRYSTALS_ALIVE: 0})
    assert removed_by(reg, view, ATTACK) == []
    assert "gate.dragon.never_on_pillar_while_flying" not in removed_by(reg, view, STAND)


def test_body_tagged_perched_plus_untagged_head_hitbox(reg):
    dets = [det("entity.minecraft.ender_dragon", 6.0, tags=["perched"]), det("hitbox.dragon.head", 5.0, tags=["hitbox_visible"])]
    view = gate_view(dimension=END, phase="dragon", detections=dets, extras={S.EXTRA_DRAGON: PERCHED_STATE, S.EXTRA_CRYSTALS_ALIVE: 0})
    assert removed_by(reg, view, ATTACK) == []


def test_flying_tag_vetoes_and_untagged_alone_is_unknown(reg):
    flying = [det("hitbox.dragon.head", 5.0, tags=["hitbox_visible", "flying"])]
    view = gate_view(dimension=END, detections=flying, extras={S.EXTRA_DRAGON: PERCHED_STATE, S.EXTRA_CRYSTALS_ALIVE: 0})
    assert "gate.dragon.perched_only" in removed_by(reg, view, ATTACK)
    assert "gate.dragon.never_on_pillar_while_flying" in removed_by(reg, view, STAND)
    untagged_only = gate_view(dimension=END, detections=M05_HITBOXES, extras={S.EXTRA_CRYSTALS_ALIVE: 0})
    assert "gate.dragon.perched_only" in removed_by(reg, untagged_only, ATTACK)
    assert "gate.dragon.never_on_pillar_while_flying" in removed_by(reg, untagged_only, STAND)  # unknown -> closed


# --- camera-down exception: perched head only ---------------------------------------------------------------------

SCAN = make_spec("endgame.walk_scanning", tags=["look_horizon_move"])
CAMERA = "gate.end.camera_down_while_moving"


def test_head_aim_lifts_camera_gate_only_for_a_perched_dragon(reg):
    head = {S.EXTRA_AIM_TARGET: S.AimTarget.DRAGON_HEAD}
    flying = gate_view(dimension=END, extras={**head, S.EXTRA_DRAGON: S.DragonState(mode=S.DragonMode.FLYING)})
    assert CAMERA in removed_by(reg, flying, SCAN)
    unknown = gate_view(dimension=END, extras=head)
    assert CAMERA in removed_by(reg, unknown, SCAN)
    perched = gate_view(dimension=END, extras={**head, S.EXTRA_DRAGON: PERCHED_STATE})
    assert removed_by(reg, perched, SCAN) == []


# --- End arrival episodes -----------------------------------------------------------------------------------------

BRIDGE = make_spec("endgame.end_bridge_west", tags=["leave_pillar_ring"])
RING = "gate.end.inside_pillar_ring"


def test_reentry_after_death_reopens_the_arrival_procedure(reg):
    first = gate_view(dimension=END, phase="dragon", reached=[S.MS_END_ARRIVED, S.MS_END_INSIDE_RING])
    assert RING in removed_by(reg, first, BRIDGE)
    reentry = gate_view(dimension=END, phase="dragon", reached=[S.MS_END_ARRIVED, S.MS_END_INSIDE_RING, S.MS_END_ARRIVED])
    assert removed_by(reg, reentry, BRIDGE) == []
    back_inside = gate_view(
        dimension=END, phase="dragon", reached=[S.MS_END_ARRIVED, S.MS_END_INSIDE_RING, S.MS_END_ARRIVED, S.MS_END_INSIDE_RING]
    )
    assert RING in removed_by(reg, back_inside, BRIDGE)


def test_confident_position_inside_the_ring_closes_the_gate_without_the_milestone(reg):
    inside = gate_view(dimension=END, phase="end_arrival", position=Vec3(0.0, 64.0, 10.0), reached=[S.MS_END_ARRIVED])
    assert RING in removed_by(reg, inside, BRIDGE)
    on_platform = gate_view(dimension=END, phase="end_arrival", position=Vec3(100.0, 49.0, 0.0), reached=[S.MS_END_ARRIVED])
    assert removed_by(reg, on_platform, BRIDGE) == []
    d = reg.evaluate(inside, None, [BRIDGE], publish=False).decision(RING)
    assert "end.pillars" in d.fact_statuses


def test_low_confidence_position_does_not_count_as_inside(reg):
    pos = Reading(value=Vec3(0.0, 64.0, 10.0), status="low_confidence", confidence=0.3, provenance=Provenance.SIM, stamp=Stamp(), source="t")
    view = gate_view(dimension=END, phase="end_arrival", position=pos, reached=[S.MS_END_ARRIVED])
    assert removed_by(reg, view, BRIDGE) == []  # still the arrival procedure by the milestones


# --- lava from detections -----------------------------------------------------------------------------------------

FIGHT = make_spec("survival.fight_zombie", tags=["melee", "combat"])
SPRINT = make_spec("overworld.sprint", tags=["sprint"])
PLACE = make_spec("portal.place_planks", tags=["place_flammable_near_lava"])


def test_lava_detection_behind_overrides_a_confident_empty_hazard_channel(reg):
    behind = gate_view(dimension=OW, hazards=[], detections=[det("hazard.lava", 1.0, yaw=180.0)])
    assert "gate.lava.no_fight_with_lava_behind" in removed_by(reg, behind, FIGHT)
    assert "gate.edge.sneak_near_edge" in removed_by(reg, behind, SPRINT)
    assert "gate.portal.scaffold_not_wood" in removed_by(reg, gate_view(dimension=OW, hazards=[], detections=[det("hazard.lava", 3.0)]), PLACE)
    ahead = gate_view(dimension=OW, hazards=[], detections=[det("hazard.lava", 1.0, yaw=5.0)])
    assert "gate.lava.no_fight_with_lava_behind" not in removed_by(reg, ahead, FIGHT)
    tracked = gate_view(dimension=OW, hazards=[], detections=[], extras={S.EXTRA_MOB_TRACKS: [{"cls": "hazard.lava", "distance_est": 1.0, "confidence": 0.9}]})
    assert "gate.lava.no_fight_with_lava_behind" in removed_by(reg, tracked, FIGHT)


def test_detections_never_prove_lava_absent(reg):
    assert "gate.lava.no_fight_with_lava_behind" in removed_by(reg, gate_view(dimension=OW, detections=[]), FIGHT)
    assert removed_by(reg, gate_view(dimension=OW, hazards=[]), FIGHT) == []  # detections unavailable: not required


def test_lava_to_the_side_counts_as_behind(reg):
    side = gate_view(dimension=OW, hazards=[hazard(HazardKind.LAVA, 1.0, yaw=85.0)])
    assert "gate.lava.no_fight_with_lava_behind" in removed_by(reg, side, FIGHT)
    front = gate_view(dimension=OW, hazards=[hazard(HazardKind.LAVA, 1.0, yaw=30.0)])
    assert removed_by(reg, front, FIGHT) == []


# --- generator robustness and namespace hygiene -------------------------------------------------------------------


def _gen(**kw: Any) -> tuple[GatedOptionGenerator, MemorySink]:
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    return GatedOptionGenerator(kw.pop("gates", None) or GateRegistry(CORE, bus=bus), bus, **kw), sink


def _directive(**kw: Any) -> Directive:
    return Directive(model_id="test", based_on_stage_epoch=0, stage="pearls", **kw)


EAT = make_spec("survival.eat", phases=["pearls"])
RAW = make_spec("motor.raw_attack")
WATER = make_spec("reflex.water_bucket_save")
BROKEN = make_spec("survival.broken", phases=["pearls"], preconditions=[PredicateSpec(name="test.raises")])
CAPPED = make_spec("survival.capped", phases=["pearls"], required_capabilities=["aim_at_screen"])
OFFCARD = make_spec("nether.offcard", phases=["pearls"])


def _nview() -> Any:
    return gate_view(dimension=NETHER, phase="pearls", detections=[], hazards=[], hud=HudState(health=20.0, hunger=20))


def test_raising_precondition_removes_only_that_skill_and_still_publishes():
    gen, sink = _gen()
    gen.predicates.register("test.raises", lambda v, a: v.nonexistent_attr, "raises AttributeError")
    os_ = gen.options(_nview(), None, skill_registry(EAT, BROKEN))
    assert "survival.eat" in os_.offered_names()
    assert ("survival.broken", f"{FILTER_PRECONDITION_ERROR}:test.raises") in os_.removed
    assert len(sink.of(OptionSetOffered)) == 1


class _BrokenGuide:
    def allowed_skills(self, phase: str | None) -> list[str]:
        raise RuntimeError("guide down")

    def route_skills(self, phase: str | None, route_id: str) -> list[str]:
        raise RuntimeError("guide down")


def test_raising_guide_capabilities_and_risk_policy_fail_closed_and_publish():
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)

    def bad_risk() -> Any:
        raise RuntimeError("policy down")

    def bad_caps() -> Any:
        raise RuntimeError("caps down")

    gates = GateRegistry(CORE, bus=bus, risk_policy=bad_risk)
    gen = GatedOptionGenerator(gates, bus, guide=_BrokenGuide(), capabilities=bad_caps)
    d = _directive(objectives=(ObjectiveSpec(kind="route", target="r1"),))
    os_ = gen.options(_nview(), d, skill_registry(EAT, CAPPED), forced=["survival.eat", "survival.capped"])
    assert (ANY_SKILL, f"{FILTER_GUIDE_ERROR}:RuntimeError") in os_.removed
    assert (ANY_SKILL, f"{FILTER_CAPABILITIES_ERROR}:RuntimeError") in os_.removed
    assert (ANY_SKILL, f"{FILTER_RISK_POLICY_ERROR}:RuntimeError") in os_.removed
    assert "survival.capped" not in os_.offered_names()  # capabilities unknown
    assert len(sink.of(OptionSetOffered)) == 1


def test_unexpected_error_yields_an_empty_logged_option_set():
    gen, sink = _gen()

    class Exploding:
        def specs(self) -> Any:
            raise RuntimeError("registry down")

    os_ = gen.options(_nview(), None, Exploding())  # type: ignore[arg-type]
    assert os_.offered == ()
    assert (ANY_SKILL, f"{FILTER_GENERATOR_ERROR}:RuntimeError") in os_.removed
    assert len(sink.of(OptionSetOffered)) == 1


def test_directive_cannot_surface_motor_or_reflex_skills():
    gen, _ = _gen()
    reg = skill_registry(EAT, RAW, WATER)
    d = _directive(
        objectives=(ObjectiveSpec(kind="skill", target="motor.raw_attack"), ObjectiveSpec(kind="skill", target="reflex.water_bucket_save")),
        preferred_skills=("motor.raw_attack",),
    )
    os_ = gen.options(_nview(), d, reg)
    assert "motor.raw_attack" not in os_.offered_names() and "reflex.water_bucket_save" not in os_.offered_names()
    assert ("motor.raw_attack", FILTER_EXCLUDED_NAMESPACE) in os_.removed
    assert ("reflex.water_bucket_save", FILTER_EXCLUDED_NAMESPACE) in os_.removed
    # forced is the only way in
    assert "reflex.water_bucket_save" in gen.options(_nview(), None, reg, forced=["reflex.water_bucket_save"]).offered_names()


def test_route_mapped_primitives_are_excluded_too():
    guide = StaticPhaseGuide(phase_skills={"pearls": ("survival.eat",)}, routes={"r1": ("motor.*",)})
    gen, _ = _gen(guide=guide)
    os_ = gen.options(_nview(), None, skill_registry(EAT, RAW), routes=["r1"])
    assert "motor.raw_attack" not in os_.offered_names()
    assert ("motor.raw_attack", FILTER_EXCLUDED_NAMESPACE) in os_.removed


def test_preferred_skills_only_boost_existing_candidates():
    guide = StaticPhaseGuide(phase_skills={"pearls": ("survival.eat",)})
    gen, _ = _gen(guide=guide)
    reg = skill_registry(EAT, OFFCARD)
    plain = {o.skill: o.score for o in gen.options(_nview(), None, reg).offered}
    d = _directive(preferred_skills=("nether.offcard", "survival.eat"))
    os_ = gen.options(_nview(), d, reg)
    assert "nether.offcard" not in os_.offered_names()
    assert ("nether.offcard", FILTER_NOT_OFFERED) in os_.removed
    boosted = {o.skill: o.score for o in os_.offered}
    assert boosted["survival.eat"] > plain["survival.eat"]


def test_capability_object_that_raises_is_unknown():
    class OddCaps(BodyCapabilities):
        def has(self, flag: str) -> bool:  # type: ignore[override]
            raise RuntimeError("odd")

    caps = OddCaps(kind=BodyKind.SIM, channels=frozenset(), has_frames=False, aim_at_screen=True)
    gen, _ = _gen(capabilities=caps)
    os_ = gen.options(_nview(), None, skill_registry(EAT, CAPPED))
    assert "survival.capped" not in os_.offered_names() and "survival.eat" in os_.offered_names()


BREATH = make_spec("reflex.breath_avoidance")


def _air_view(air: int | None) -> Any:
    return gate_view(dimension=NETHER, phase="pearls", detections=[], hazards=[], hud=HudState(health=20.0, hunger=20, air=air))


def test_low_air_offers_the_breath_reflex_first_without_a_directive():
    # live S1 2026-10-06 (pause tier): air 3 -> 1 and 3 HP lost; no offered option could surface the player
    gen, _ = _gen()
    reg = skill_registry(EAT, BREATH)
    os_ = gen.options(_air_view(2), None, reg)
    assert os_.offered[0].skill == "reflex.breath_avoidance"
    assert "survival.eat" in os_.offered_names()


def test_breath_reflex_not_offered_with_air_to_spare_or_unknown():
    gen, _ = _gen()
    reg = skill_registry(EAT, BREATH)
    for air in (10, 4, None):
        assert "reflex.breath_avoidance" not in gen.options(_air_view(air), None, reg).offered_names()


def test_directive_still_cannot_surface_the_breath_reflex_and_situations_can_be_disabled():
    reg = skill_registry(EAT, BREATH)
    d = _directive(objectives=(ObjectiveSpec(kind="skill", target="reflex.breath_avoidance"),))
    gen, _ = _gen()
    os_ = gen.options(_air_view(10), d, reg)
    assert ("reflex.breath_avoidance", FILTER_EXCLUDED_NAMESPACE) in os_.removed
    off, _ = _gen(situational=())
    assert "reflex.breath_avoidance" not in off.options(_air_view(1), None, reg).offered_names()


async def test_coded_screen_takes_the_situational_breath_reflex_before_a_supervisor_fallback():
    # the LLM arbiter runs the coded screen first: the low-air reflex (score 90 >= the forced floor) is an
    # alarm response and beats the iron-deadline staircase the supervisor forced in live S1
    from rsg.arbiter import CodedScheduler
    from rsg.arbiter.testing import arbiter_view, offer, option_set

    gen, _ = _gen()
    reg = skill_registry(EAT, BREATH)
    score = next(o.score for o in gen.options(_air_view(1), None, reg).offered if o.skill == "reflex.breath_avoidance")
    os_ = option_set(offer("overworld.staircase_down", 100.0), offer("reflex.breath_avoidance", score), offer("survival.eat", 1.0))
    d = await CodedScheduler(facts=CORE).choose(arbiter_view(), None, os_)
    assert d.chosen == "reflex.breath_avoidance"
