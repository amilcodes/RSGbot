"""Every supervisor.* predicate named in core data is registered, and each one fails closed."""

import pytest

from rsg.core.catalogs import load_invariants
from rsg.core.knowledge import PhaseId, load_phase_table
from rsg.core.ledger import CoordKind
from rsg.core.observation import (
    Detection,
    EffectReading,
    EyeBehaviour,
    EyeThrow,
    F3Readout,
    HudState,
    Reading,
    ScreenState,
    ScreenType,
)
from rsg.core.predicates import PredicateSpec
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Dimension, Vec3
from rsg.supervisor import SUPERVISOR_PREDICATES
from rsg.supervisor.signals import parse_contents, parse_item_label
from rsg.supervisor.testing import coord, det, inventory, make_supervisor, sup_view


@pytest.fixture
def sup():
    s, _bus, _sink = make_supervisor()
    return s


def ev(sup, name, view, **args):
    return sup.predicates.evaluate(PredicateSpec(name=name, args=args), view)


def test_every_supervisor_name_in_core_data_is_registered(sup):
    table = load_phase_table()
    names = {n for n in table.condition_predicate_names() if n.startswith("supervisor.")}
    names |= {i.check for i in load_invariants()}
    registered = set(sup.predicates.names())
    assert names <= registered, names - registered
    # and nothing registered under supervisor.* that core data does not name (no dead predicates)
    assert {n for n in registered if n.startswith("supervisor.")} == names


def test_predicate_table_states_unknown_policy():
    for name, (_fn, desc, _unk) in SUPERVISOR_PREDICATES.items():
        assert name.startswith("supervisor.") and desc


def test_no_structure_chosen(sup):
    v = sup_view(0)
    assert ev(sup, "supervisor.no_structure_chosen", v).effective is True
    chosen = coord(CoordKind.VILLAGE, Dimension.OVERWORLD, Vec3(10, 64, 10), attrs={"chosen": True})
    assert ev(sup, "supervisor.no_structure_chosen", sup_view(0, coords=[chosen])).effective is False
    seen = coord(CoordKind.VILLAGE, Dimension.OVERWORLD, Vec3(10, 64, 10))
    assert ev(sup, "supervisor.no_structure_chosen", sup_view(0, coords=[seen])).effective is True
    sup.ctx.structure_choice = "shipwreck"
    assert ev(sup, "supervisor.no_structure_chosen", v).effective is False


def test_no_iron_in_hand_unknown_takes_the_safe_branch(sup):
    assert ev(sup, "supervisor.no_iron_in_hand", sup_view(0)).value is None
    assert ev(sup, "supervisor.no_iron_in_hand", sup_view(0)).effective is True  # default on_unknown TRUE
    assert ev(sup, "supervisor.no_iron_in_hand", sup_view(0, inventory_snapshot=inventory({"minecraft:dirt": 3}))).value is True
    assert ev(sup, "supervisor.no_iron_in_hand", sup_view(0, inventory_snapshot=inventory({"minecraft:iron_ore": 2}))).value is False
    assert ev(sup, "supervisor.no_iron_in_hand", sup_view(0, inventory_snapshot=inventory({"minecraft:water_bucket": 1}))).value is False


KIT = {
    "minecraft:bucket": 1,
    "minecraft:flint_and_steel": 1,
    "minecraft:iron_pickaxe": 1,
    "minecraft:shield": 1,
    "minecraft:stone_axe": 1,
    "minecraft:oak_boat": 1,
    "minecraft:white_bed": 1,
    "minecraft:cobblestone": 64,
    "minecraft:cooked_beef": 40,
}


def test_kit_incomplete_uses_the_goal_graph(sup):
    assert ev(sup, "supervisor.kit_incomplete", sup_view(0, inventory_snapshot=inventory(KIT))).value is False
    short = dict(KIT, **{"minecraft:cobblestone": 10})
    assert ev(sup, "supervisor.kit_incomplete", sup_view(0, inventory_snapshot=inventory(short))).value is True
    hungry = dict(KIT, **{"minecraft:cooked_beef": 2})
    assert ev(sup, "supervisor.kit_incomplete", sup_view(0, inventory_snapshot=inventory(hungry))).value is True
    assert ev(sup, "supervisor.kit_incomplete", sup_view(0)).value is None


def test_exposed_on_surface(sup):
    assert ev(sup, "supervisor.exposed_on_surface", sup_view(0, dimension=Dimension.OVERWORLD)).value is True
    assert ev(sup, "supervisor.exposed_on_surface", sup_view(0, dimension=Dimension.NETHER)).value is False
    sealed = {"survival.enclosure": {"walled_in": True, "roofed": True, "wall_thickness_blocks": 2}}
    assert ev(sup, "supervisor.exposed_on_surface", sup_view(0, dimension=Dimension.OVERWORLD, extras=sealed)).value is False
    open_ = {"survival.enclosure": {"walled_in": True, "roofed": False}}
    assert ev(sup, "supervisor.exposed_on_surface", sup_view(0, dimension=Dimension.OVERWORLD, extras=open_)).value is True
    unknown = ev(sup, "supervisor.exposed_on_surface", sup_view(0))
    assert unknown.value is None and unknown.effective is True
    # live 2026-11-16: a pie_scan hid F3 and the Nether reading went stale under the floor; dusk fired in the Nether
    stamp = sup_view(0).stamp
    stale_nether = Reading(value=Dimension.NETHER, status="stale", confidence=0.7, provenance=Provenance.PIXEL_OVERLAY, stamp=stamp, source="t")
    assert ev(sup, "supervisor.exposed_on_surface", sup_view(0, dimension=stale_nether)).value is False
    stale_ow = Reading(value=Dimension.OVERWORLD, status="stale", confidence=0.7, provenance=Provenance.PIXEL_OVERLAY, stamp=stamp, source="t")
    assert ev(sup, "supervisor.exposed_on_surface", sup_view(0, dimension=stale_ow)).value is None


def _bed(pos, eid="bed_spawn-1", **attrs):
    return coord(CoordKind.BED_SPAWN, Dimension.OVERWORLD, pos, entry_id=eid, attrs={"confirmed_by_message": True, **attrs}, provenance=Provenance.PIXEL_OVERLAY)


def test_respawn_and_chest_near_anchor(sup):
    portal = coord(CoordKind.OW_PORTAL, Dimension.OVERWORLD, Vec3(0, 64, 0))
    args = {"anchor": "ow_portal", "max_blocks": 8}
    assert ev(sup, "supervisor.respawn_set_near", sup_view(0), **args).value is None  # no anchor yet
    assert ev(sup, "supervisor.respawn_set_near", sup_view(0, coords=[portal]), **args).value is False
    near = _bed(Vec3(3, 64, 0))
    assert ev(sup, "supervisor.respawn_set_near", sup_view(0, coords=[portal, near]), **args).value is True
    far = _bed(Vec3(30, 64, 0))
    assert ev(sup, "supervisor.respawn_set_near", sup_view(0, coords=[portal, far]), **args).value is False
    unconfirmed = coord(CoordKind.BED_SPAWN, Dimension.OVERWORLD, Vec3(1, 64, 0), attrs={})
    assert ev(sup, "supervisor.respawn_set_near", sup_view(0, coords=[portal, unconfirmed]), **args).value is False
    inactive = _bed(Vec3(1, 64, 0), active=False)
    assert ev(sup, "supervisor.respawn_set_near", sup_view(0, coords=[portal, inactive]), **args).value is False
    chest = coord(CoordKind.SPARE_KIT_CHEST, Dimension.OVERWORLD, Vec3(2, 64, 2))
    assert ev(sup, "supervisor.spare_kit_chest_near", sup_view(0, coords=[portal, chest]), **args).value is True
    boom = coord(CoordKind.SPARE_KIT_CHEST, Dimension.OVERWORLD, Vec3(2, 64, 2), attrs={"destroyed": True})
    assert ev(sup, "supervisor.spare_kit_chest_near", sup_view(0, coords=[portal, boom]), **args).value is False


def test_portal_lit(sup):
    assert ev(sup, "supervisor.portal_lit", sup_view(0)).effective is False
    assert ev(sup, "supervisor.portal_lit", sup_view(0, reached=["portal.lit"])).value is True
    assert ev(sup, "supervisor.portal_lit", sup_view(0, coords=[coord(CoordKind.OW_PORTAL, Dimension.OVERWORLD, Vec3(0, 64, 0))])).value is True


def test_nether_conditions(sup):
    assert ev(sup, "supervisor.structure_bearing_known", sup_view(0)).value is False
    b = coord(CoordKind.BASTION, Dimension.NETHER, Vec3(200, 70, 30), attrs={"bastion_type": "stables"}, provenance=Provenance.CALCULATED)
    assert ev(sup, "supervisor.structure_bearing_known", sup_view(0, coords=[b])).value is True
    assert ev(sup, "supervisor.bastion_is_stables", sup_view(0, coords=[b])).value is True
    assert ev(sup, "supervisor.bastion_is_stables", sup_view(0, extras={"nether.bastion_type": "bridge"})).value is False
    assert ev(sup, "supervisor.bastion_is_stables", sup_view(0)).effective is False
    search = {"nether.search_progress": {"exhausted": True, "quadrants_searched": 4}}
    assert ev(sup, "supervisor.inner_quadrants_exhausted", sup_view(0, extras=search)).value is True
    assert ev(sup, "supervisor.inner_quadrants_exhausted", sup_view(0, extras=search, coords=[b])).value is False
    assert ev(sup, "supervisor.inner_quadrants_exhausted", sup_view(0)).effective is False


def test_gold_gone_short_of_target(sup):
    gone = {"nether.bastion_gold": {"exhausted": True}}
    inv = inventory({"minecraft:ender_pearl": 6})
    assert ev(sup, "supervisor.gold_gone_short_of_target", sup_view(0, extras=gone, inventory_snapshot=inv)).value is True
    with_gold = inventory({"minecraft:ender_pearl": 6, "minecraft:gold_ingot": 10})
    assert ev(sup, "supervisor.gold_gone_short_of_target", sup_view(0, extras=gone, inventory_snapshot=with_gold)).value is False
    enough = inventory({"minecraft:ender_pearl": 14})
    assert ev(sup, "supervisor.gold_gone_short_of_target", sup_view(0, extras=gone, inventory_snapshot=enough)).value is False
    # no bastion-gold signal: never switch route on a guess
    assert ev(sup, "supervisor.gold_gone_short_of_target", sup_view(0, inventory_snapshot=inv)).effective is False


def test_following_eyes_raises_the_pearl_target():
    from rsg.supervisor import ClockConfig, SupervisorConfig

    s, _b, _k = make_supervisor(config=SupervisorConfig(clock=ClockConfig(following_eyes=True)))
    gone = {"nether.bastion_gold": {"exhausted": True}}
    v = sup_view(0, extras=gone, inventory_snapshot=inventory({"minecraft:ender_pearl": 15}))
    assert ev(s, "supervisor.gold_gone_short_of_target", v).value is True


def _blaze(charging=True):
    return Detection(cls="entity.minecraft.blaze", distance_est=6.0, confidence=0.9, tags=("charging",) if charging else ())


def test_blazes_charging_without_fire_resistance(sup):
    two = [_blaze(), _blaze()]
    assert ev(sup, "supervisor.blazes_charging_without_fire_res", sup_view(0, detections=two), min_blazes=2).value is True
    one = [_blaze(), _blaze(charging=False)]
    assert ev(sup, "supervisor.blazes_charging_without_fire_res", sup_view(0, detections=one), min_blazes=2).value is False
    potion = HudState(health=20, hunger=20, effects=(EffectReading(effect="minecraft:fire_resistance", remaining_s=100),))
    assert ev(sup, "supervisor.blazes_charging_without_fire_res", sup_view(0, detections=two, hud=potion), min_blazes=2).value is False
    assert ev(sup, "supervisor.blazes_charging_without_fire_res", sup_view(0), min_blazes=2).effective is False


def test_blaze_threshold_follows_a_stricter_risk_policy(sup):
    from rsg.core.directive import RiskPolicyUpdate
    from rsg.supervisor.testing import make_directive

    sup.directives.submit(make_directive(sup, risk_policy=RiskPolicyUpdate(max_charging_blazes_without_fire_res=0)))
    v = sup_view(0, detections=[_blaze()])
    assert ev(sup, "supervisor.blazes_charging_without_fire_res", v, min_blazes=2).value is True


def test_eye_sank(sup):
    assert ev(sup, "supervisor.eye_sank", sup_view(0)).effective is False
    sinking = EyeThrow(throw_id=1, behaviour=EyeBehaviour.SINKING)
    assert ev(sup, "supervisor.eye_sank", sup_view(0, eye=sinking)).value is True
    rising = EyeThrow(throw_id=1, behaviour=EyeBehaviour.RISING)
    assert ev(sup, "supervisor.eye_sank", sup_view(0, eye=rising)).value is False
    entry = coord(CoordKind.EYE_THROW, Dimension.OVERWORLD, Vec3(0, 70, 0), attrs={"behaviour": "sinking"})
    assert ev(sup, "supervisor.eye_sank", sup_view(0, coords=[entry])).value is True


def test_bedrock_without_stone_bricks(sup):
    bedrock = F3Readout(targeted_block=BlockPos(5, 4, 5), targeted_block_id="minecraft:bedrock")
    assert ev(sup, "supervisor.bedrock_without_stone_bricks", sup_view(0, f3=bedrock)).value is True
    bricks = [det("block.minecraft.stone_bricks", 3.0)]
    assert ev(sup, "supervisor.bedrock_without_stone_bricks", sup_view(0, f3=bedrock, detections=bricks)).value is False
    dig = {"endgame.dig": {"bedrock_reached": True, "stone_bricks_seen": True}}
    assert ev(sup, "supervisor.bedrock_without_stone_bricks", sup_view(0, extras=dig)).value is False
    entered = coord(CoordKind.STRONGHOLD_ENTRANCE, Dimension.OVERWORLD, Vec3(0, 30, 0))
    assert ev(sup, "supervisor.bedrock_without_stone_bricks", sup_view(0, f3=bedrock, coords=[entered])).value is False


def test_stronghold_conditions(sup):
    assert ev(sup, "supervisor.frames_filled_but_one", sup_view(0)).effective is False
    frames = {"endgame.portal_frames": {"visible": True, "filled": 11, "total": 12}}
    assert ev(sup, "supervisor.frames_filled_but_one", sup_view(0, extras=frames)).value is True
    frames = {"endgame.portal_frames": {"visible": True, "filled": 3, "total": 12}}
    assert ev(sup, "supervisor.frames_filled_but_one", sup_view(0, extras=frames)).value is False
    deep = {"endgame.stronghold_search": {"depth_rooms": 11}}
    assert ev(sup, "supervisor.dfs_depth_exceeds", sup_view(0, extras=deep), max_rooms=10).value is True
    ok = {"endgame.stronghold_search": {"depth_rooms": 10}}
    assert ev(sup, "supervisor.dfs_depth_exceeds", sup_view(0, extras=ok), max_rooms=10).value is False


def test_end_conditions(sup):
    inside = sup_view(0, dimension=Dimension.END, position=Vec3(10, 64, -20))
    assert ev(sup, "supervisor.inside_pillar_ring", inside).value is True
    outside = sup_view(0, dimension=Dimension.END, position=Vec3(100, 49, 0))
    assert ev(sup, "supervisor.inside_pillar_ring", outside).value is False
    assert ev(sup, "supervisor.inside_pillar_ring", sup_view(0, dimension=Dimension.OVERWORLD, position=Vec3(0, 64, 0))).value is False
    assert ev(sup, "supervisor.inside_pillar_ring", sup_view(0)).effective is False
    gap = {"endgame.arrival": {"kind": "gap"}}
    assert ev(sup, "supervisor.platform_gap", sup_view(0, extras=gap)).value is True
    assert ev(sup, "supervisor.platform_buried", sup_view(0, extras=gap)).value is False
    assert ev(sup, "supervisor.platform_buried", sup_view(0, extras={"endgame.arrival": {"kind": "buried"}})).value is True
    assert ev(sup, "supervisor.platform_gap", sup_view(0, extras={"endgame.arrival": {"kind": "sideways"}})).effective is False


def test_credits_and_end_death(sup):
    assert ev(sup, "supervisor.credits_seen", sup_view(0, screen=ScreenState(screen=ScreenType.CREDITS))).value is True
    assert ev(sup, "supervisor.credits_seen", sup_view(0, screen=ScreenState(screen=ScreenType.IN_GAME))).value is False
    assert ev(sup, "supervisor.died_in_end", sup_view(0)).value is False
    sup.ctx.end_death_pending = True
    assert ev(sup, "supervisor.died_in_end", sup_view(0)).value is True


def test_low_confidence_readings_never_prove_a_positive_condition(sup):
    low = Reading.ok(F3Readout(dimension=Dimension.END, xyz=Vec3(0, 64, 0)), provenance=Provenance.SIM, stamp=Stamp(), source="t", confidence=0.3)
    v = sup_view(0, f3=low)
    assert ev(sup, "supervisor.inside_pillar_ring", v).effective is False
    assumed = Reading.ok(EyeThrow(throw_id=1, behaviour=EyeBehaviour.SINKING), provenance=Provenance.ASSUMED, stamp=Stamp(), source="t")
    assert ev(sup, "supervisor.eye_sank", sup_view(0, eye=assumed)).value is False


def test_chest_content_labels():
    assert parse_item_label("ender_pearl") == ("minecraft:ender_pearl", None)
    assert parse_item_label("potion[fire_resistance]") == ("minecraft:potion", "fire_resistance")
    assert parse_contents({"ender_pearl": 12, "blaze_rod": 0}) == {("minecraft:ender_pearl", None): 12}
    assert parse_contents({"ender_pearl": "lots"}) is None
    assert parse_contents(None) is None


def test_predicates_are_bound_to_one_supervisor():
    """Registering a second supervisor into the same registry is refused (one context per run)."""
    s1, _b, _k = make_supervisor()
    with pytest.raises(ValueError):
        make_supervisor(predicates=s1.predicates)
    s2, _b, _k = make_supervisor(predicates=s1.predicates, replace_predicates=True)
    assert s2.predicates is s1.predicates
    assert PhaseId(s2.phase) is PhaseId.OVERWORLD_KIT


def test_no_surface_lava_found(sup):
    assert ev(sup, "supervisor.no_surface_lava_found", sup_view(0)).value is True
    pool = coord(CoordKind.LAVA_POOL, Dimension.OVERWORLD, Vec3(30, 63, 4))
    assert ev(sup, "supervisor.no_surface_lava_found", sup_view(0, coords=[pool])).value is False
    cave = coord(CoordKind.CAVE_LAVA, Dimension.OVERWORLD, Vec3(30, 9, 4))
    assert ev(sup, "supervisor.no_surface_lava_found", sup_view(0, coords=[cave])).value is True
    assert ev(sup, "supervisor.no_surface_lava_found", sup_view(0, reached=["portal.lava_found"])).value is False
