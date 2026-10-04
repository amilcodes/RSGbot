"""Piglin rules (gold before view, the 16-block disturbance rule, never hit), bastions, fortress."""

import pytest

from rsg.core.knowledge import FactBase
from rsg.core.ledger import CoordKind
from rsg.core.observation import HudState, Reading, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Vec3
from rsg.gates import GateRegistry
from rsg.gates import signals as S
from rsg.gates.testing import coord, det, gate_view, make_spec

NETHER = Dimension.NETHER


@pytest.fixture(scope="module")
def facts() -> FactBase:
    return FactBase.load_core()


@pytest.fixture(scope="module")
def reg(facts) -> GateRegistry:
    return GateRegistry(facts)


def removed_by(reg, view, spec) -> list[str]:
    return reg.evaluate(view, None, [spec], publish=False).blocked_by(spec.name)


def nv(**kw):
    return gate_view(dimension=NETHER, **kw)


# --- gold before view ---------------------------------------------------------------------------------------

BARTER = make_spec("nether.booth_barter", tags=["barter", "approach_piglins"])
ENTER = make_spec("nether.enter_bastion", tags=["enter_bastion"])
GOLD_WORN = S.ArmorWorn(items=("minecraft:golden_boots",))


def test_no_piglin_approach_until_gold_armour_verified(reg):
    assert "gate.piglin.gold_before_view" in removed_by(reg, nv(), BARTER)
    assert "gate.piglin.gold_before_view" in removed_by(reg, nv(reached=[S.MS_GOLD_BOOTS_ON]), BARTER)  # milestone alone is not a read
    worn = nv(extras={S.EXTRA_ARMOR_WORN: GOLD_WORN})
    assert removed_by(reg, worn, BARTER) == []
    no_gold = nv(extras={S.EXTRA_ARMOR_WORN: S.ArmorWorn(items=("minecraft:iron_helmet",))})
    assert "gate.piglin.gold_before_view" in removed_by(reg, no_gold, BARTER)


def test_hud_armour_zero_contradicts_a_gold_claim(reg):
    view = nv(extras={S.EXTRA_ARMOR_WORN: GOLD_WORN}, hud=HudState(armor=0))
    assert "gate.piglin.gold_before_view" in removed_by(reg, view, ENTER)


def test_gold_armour_claim_must_be_evidence(reg):
    assumed = Reading.ok(GOLD_WORN, provenance=Provenance.ASSUMED, stamp=Stamp(), source="skill")
    assert "gate.piglin.gold_before_view" in removed_by(reg, nv(extras={S.EXTRA_ARMOR_WORN: assumed}), BARTER)


def test_gold_gate_is_nether_only(reg):
    assert removed_by(reg, gate_view(dimension=Dimension.OVERWORLD), BARTER) == []


# --- the 16-block disturbance rule ----------------------------------------------------------------------------

OPEN = make_spec("nether.loot_chest", tags=["open_chest"])
BREAK_GOLD = make_spec("nether.mine_gold_blocks", tags=["break_gold_block"])
BREAK_ORE = make_spec("nether.mine_gold_ore", tags=["mine_nether_gold"])
BREAK_CHEST = make_spec("nether.break_chest", tags=["break_chest"])
DISTURB = [OPEN, BREAK_GOLD, BREAK_ORE, BREAK_CHEST]
WALLED = S.Enclosure(walled_in=True, roofed=True, interior_height_blocks=2.0, wall_thickness_blocks=1)
GATE = "gate.piglin.no_container_or_gold_near"


def blocked(reg, view) -> set[str]:
    ev = reg.evaluate(view, None, DISTURB, publish=False)
    return {s for s, g in ev.removed if g == GATE}


def test_piglin_inside_16_blocks_removes_every_disturbance(reg):
    assert blocked(reg, nv(detections=[det("entity.minecraft.piglin", 15.0)])) == {s.name for s in DISTURB}


def test_piglin_exactly_at_the_radius_counts(reg):
    assert blocked(reg, nv(detections=[det("entity.minecraft.piglin", 16.0)])) == {s.name for s in DISTURB}


def test_piglin_beyond_16_blocks_allows_disturbance(reg):
    assert blocked(reg, nv(detections=[det("entity.minecraft.piglin", 17.0)])) == set()


def test_piglin_with_unknown_distance_counts_as_near(reg):
    assert blocked(reg, nv(detections=[det("entity.minecraft.piglin", None)])) == {s.name for s in DISTURB}


def test_walls_restore_chest_opening_only(reg):
    view = nv(detections=[det("entity.minecraft.piglin", 8.0)], extras={S.EXTRA_ENCLOSURE: WALLED})
    assert blocked(reg, view) == {BREAK_GOLD.name, BREAK_ORE.name, BREAK_CHEST.name}


def test_out_of_view_tracked_piglin_counts(reg):
    tracks = {S.EXTRA_MOB_TRACKS: (det("entity.minecraft.piglin", 12.0),)}
    assert blocked(reg, nv(detections=[], extras=tracks)) == {s.name for s in DISTURB}


def test_unconfident_tracks_keep_the_gate_closed(reg):
    stale = Reading(value=(), status=ReadingStatus.STALE, confidence=1.0, provenance=Provenance.SIM, stamp=Stamp(), source="t")
    assert blocked(reg, nv(detections=[], extras={S.EXTRA_MOB_TRACKS: stale})) == {s.name for s in DISTURB}


def test_unknown_detections_keep_the_gate_closed(reg):
    assert blocked(reg, nv()) == {s.name for s in DISTURB}
    low = Reading(value=(), status=ReadingStatus.LOW_CONFIDENCE, confidence=0.4, provenance=Provenance.SIM, stamp=Stamp(), source="t")
    assert blocked(reg, nv(detections=low)) == {s.name for s in DISTURB}


def test_zombified_piglins_are_not_piglins_for_this_rule(reg):
    assert blocked(reg, nv(detections=[det("entity.minecraft.zombified_piglin", 3.0)])) == set()


def test_anger_radius_comes_from_the_fact(reg, facts):
    d = reg.evaluate(nv(detections=[det("entity.minecraft.piglin", 15.0)]), None, DISTURB, publish=False).decision(GATE)
    assert d.fact_statuses["piglin.gold_anger_radius"] == "cited"
    assert facts.num("piglin.gold_anger_radius") == 16


# --- never hit ------------------------------------------------------------------------------------------------


def test_never_hit_a_piglin(reg):
    hit = make_spec("nether.hit_piglin", tags=["attack_piglin"])
    for view in (nv(), nv(detections=[]), nv(extras={S.EXTRA_ARMOR_WORN: GOLD_WORN}, detections=[])):
        assert "gate.piglin.never_hit" in removed_by(reg, view, hit)


def test_no_fireball_deflection_with_zombified_piglins_in_view(reg):
    deflect = make_spec("nether.deflect_ghast_fireball", tags=["deflect_fireball"])
    assert "gate.zpiglin.no_fireball_deflect" in removed_by(reg, nv(detections=[det("entity.minecraft.zombified_piglin", 40.0)]), deflect)
    assert "gate.zpiglin.no_fireball_deflect" in removed_by(reg, nv(), deflect)
    assert removed_by(reg, nv(detections=[det("entity.minecraft.ghast", 30.0)]), deflect) == []


# --- bastions ------------------------------------------------------------------------------------------------

LOOT = make_spec("nether.loot_bastion_gold", tags=["loot_bastion"])
HERE = Vec3(100.0, 70.0, 100.0)


def bastion(t: str, x: float, wall: float = 0.0):
    return coord(CoordKind.BASTION, NETHER, Vec3(x, 70.0, 100.0), attrs={"bastion_type": t}, entry_id=f"b-{t}-{x}", wall=wall)


def test_stables_is_skipped(reg):
    stables = nv(position=HERE, coords=[bastion("stables", 120.0)])
    assert "gate.bastion.stables_skip" in removed_by(reg, stables, LOOT)
    bridge = nv(position=HERE, coords=[bastion("bridge", 120.0)])
    assert removed_by(reg, bridge, LOOT) == []


def test_unclassified_bastion_is_not_entered(reg):
    assert "gate.bastion.stables_skip" in removed_by(reg, nv(position=HERE), LOOT)
    assert "gate.bastion.stables_skip" in removed_by(reg, nv(position=HERE, coords=[bastion("unknown", 120.0)]), LOOT)


def test_nearest_bastion_decides(reg):
    view = nv(position=HERE, coords=[bastion("bridge", 110.0), bastion("stables", 400.0)])
    assert removed_by(reg, view, LOOT) == []
    view2 = nv(position=HERE, coords=[bastion("bridge", 400.0), bastion("stables", 110.0)])
    assert "gate.bastion.stables_skip" in removed_by(reg, view2, LOOT)


def test_classifier_reading_and_any_stables_evidence(reg):
    assert removed_by(reg, nv(extras={S.EXTRA_BASTION_TYPE: "housing"}), LOOT) == []
    conflict = nv(position=HERE, coords=[bastion("bridge", 110.0)], extras={S.EXTRA_BASTION_TYPE: "stables"})
    assert "gate.bastion.stables_skip" in removed_by(reg, conflict, LOOT)


def test_treasure_room_never_entered(reg):
    for spec in (make_spec("nether.enter_treasure_room_fast", tags=[]), make_spec("nether.treasure_loot", tags=["enter_treasure_room"])):
        view = nv(position=HERE, coords=[bastion("treasure", 110.0)], extras={S.EXTRA_ARMOR_WORN: GOLD_WORN})
        assert "gate.bastion.no_treasure_room" in removed_by(reg, view, spec)


# --- fortress ------------------------------------------------------------------------------------------------


def test_no_trades_with_wither_skeletons(reg):
    melee = make_spec("nether.fight_wither_skeleton", tags=["melee_wither_skeleton"])
    assert "gate.wither_skeleton.no_trades" in removed_by(reg, nv(detections=[det("entity.minecraft.wither_skeleton", 30.0)]), melee)
    assert "gate.wither_skeleton.no_trades" in removed_by(reg, nv(), melee)
    assert removed_by(reg, nv(detections=[]), melee) == []


def test_blazes_only_from_the_bunker(reg):
    fight = make_spec("nether.blaze_fight", tags=["fight_blaze_open"])
    assert "gate.blaze.doorway_only" in removed_by(reg, nv(), fight)
    good = S.BlazeBunker(in_bunker=True, doorway_width_blocks=1, doorway_height_blocks=2.0, spawner_distance_blocks=1.5)
    assert removed_by(reg, nv(extras={S.EXTRA_BLAZE_BUNKER: good}), fight) == []
    for bad in (
        S.BlazeBunker(in_bunker=False, doorway_width_blocks=1, doorway_height_blocks=2.0, spawner_distance_blocks=1.5),
        S.BlazeBunker(in_bunker=True, doorway_width_blocks=2, doorway_height_blocks=2.0, spawner_distance_blocks=1.5),
        # wither skeletons (2.4) fit
        S.BlazeBunker(in_bunker=True, doorway_width_blocks=1, doorway_height_blocks=3.0, spawner_distance_blocks=1.5),
        S.BlazeBunker(in_bunker=True, doorway_width_blocks=None, doorway_height_blocks=2.0, spawner_distance_blocks=1.5),
        # catalog: '1-2 blocks from the spawner'
        S.BlazeBunker(in_bunker=True, doorway_width_blocks=1, doorway_height_blocks=2.0),
        S.BlazeBunker(in_bunker=True, doorway_width_blocks=1, doorway_height_blocks=2.0, spawner_distance_blocks=10.0),
        S.BlazeBunker(in_bunker=True, doorway_width_blocks=1, doorway_height_blocks=2.0, spawner_distance_blocks=0.5),
    ):
        assert "gate.blaze.doorway_only" in removed_by(reg, nv(extras={S.EXTRA_BLAZE_BUNKER: bad}), fight), bad


def test_blaze_gate_reports_conservative_facts(reg):
    d = reg.evaluate(nv(), None, [], publish=False).decision("gate.blaze.doorway_only")
    assert d.used_conservative_fact
    assert d.fact_statuses["fire_resistance.blocks_blaze_fireball"] == "conflicting"


def test_walled_lava_crossings_only(reg):
    for tag in ("cross_open_lava_unwalled", "tunnel_1x2_plain"):
        spec = make_spec(f"nether.t_{tag}", tags=[tag])
        assert "gate.nether.walled_crossings" in removed_by(reg, nv(detections=[]), spec)
    walled = make_spec("nether.walled_bridge", tags=["lava_adjacent"])
    assert "gate.nether.walled_crossings" not in removed_by(reg, nv(), walled)
