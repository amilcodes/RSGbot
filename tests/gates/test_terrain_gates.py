"""Edges, lava, digging, boats, portal casting, shelters, banking, golems."""

from typing import Any

import pytest

from rsg.core.directive import RiskPolicy
from rsg.core.knowledge import FactBase
from rsg.core.ledger import CoordKind
from rsg.core.observation import EffectReading, HazardKind, HudState
from rsg.core.units import Dimension, Vec3
from rsg.gates import GateRegistry
from rsg.gates import signals as S
from rsg.gates.testing import coord, gate_view, hazard, inventory, make_spec


@pytest.fixture(scope="module")
def facts() -> FactBase:
    return FactBase.load_core()


@pytest.fixture(scope="module")
def reg(facts) -> GateRegistry:
    return GateRegistry(facts)


def removed_by(reg, view, spec) -> list[str]:
    return reg.evaluate(view, None, [spec], publish=False).blocked_by(spec.name)


OW = Dimension.OVERWORLD
SPRINT = make_spec("motor.sprint_to", tags=["sprint"])
WALK = make_spec("overworld.walk_unsneaked", tags=["unsneaked_move_near_edge"])
EDGE = "gate.edge.sneak_near_edge"


# --- edge sneaking ---------------------------------------------------------------------------------------------


def test_sneak_near_a_deep_drop(reg):
    view = gate_view(dimension=OW, hazards=[hazard(HazardKind.DROP, 1.5, depth=6.0)])
    assert EDGE in removed_by(reg, view, SPRINT) and EDGE in removed_by(reg, view, WALK)


def test_shallow_drop_is_not_an_edge(reg):
    view = gate_view(dimension=OW, hazards=[hazard(HazardKind.DROP, 1.0, depth=3.0)])  # voluntary drop limit 3
    assert removed_by(reg, view, SPRINT) == []


def test_drop_of_unknown_depth_or_distance_is_an_edge(reg):
    assert EDGE in removed_by(reg, gate_view(dimension=OW, hazards=[hazard(HazardKind.DROP, 1.0, depth=None)]), SPRINT)
    assert EDGE in removed_by(reg, gate_view(dimension=OW, hazards=[hazard(HazardKind.DROP, None, depth=10.0)]), SPRINT)


@pytest.mark.parametrize("kind", [HazardKind.LAVA, HazardKind.VOID, HazardKind.UNKNOWN])
def test_lava_void_and_unclassified_hazards_are_edges(reg, kind):
    assert EDGE in removed_by(reg, gate_view(dimension=OW, hazards=[hazard(kind, 1.9)]), SPRINT)


def test_edge_beyond_the_margin_is_fine(reg):
    view = gate_view(dimension=OW, hazards=[hazard(HazardKind.DROP, 3.0, depth=20.0)])
    assert removed_by(reg, view, SPRINT) == []


def test_risk_policy_in_force_widens_the_margin(facts):
    policy = {"p": RiskPolicy()}
    reg = GateRegistry(facts, risk_policy=lambda: policy["p"])
    view = gate_view(dimension=OW, hazards=[hazard(HazardKind.DROP, 3.0, depth=20.0)])
    assert removed_by(reg, view, SPRINT) == []
    policy["p"] = RiskPolicy(edge_sneak_margin_blocks=4.0)
    assert EDGE in removed_by(reg, view, SPRINT)
    policy["p"] = RiskPolicy(max_voluntary_drop_blocks=0)
    shallow = gate_view(dimension=OW, hazards=[hazard(HazardKind.DROP, 1.0, depth=2.0)])
    assert EDGE in removed_by(reg, shallow, SPRINT)


def test_unknown_hazards_fail_closed(reg):
    assert EDGE in removed_by(reg, gate_view(dimension=OW), SPRINT)


def test_no_hazards_confidently_seen_allows_sprinting(reg):
    assert removed_by(reg, gate_view(dimension=OW, hazards=[]), SPRINT) == []


# --- lava -----------------------------------------------------------------------------------------------------

FIGHT = make_spec("survival.fight_zombie", tags=["melee", "combat"])


def test_never_fight_with_lava_behind(reg):
    behind = gate_view(dimension=OW, hazards=[hazard(HazardKind.LAVA, 1.5, yaw=170.0)])
    assert "gate.lava.no_fight_with_lava_behind" in removed_by(reg, behind, FIGHT)
    side = gate_view(dimension=OW, hazards=[hazard(HazardKind.LAVA, 1.5, yaw=95.0)])
    assert "gate.lava.no_fight_with_lava_behind" in removed_by(reg, side, FIGHT)
    unknown_bearing = gate_view(dimension=OW, hazards=[hazard(HazardKind.LAVA, 1.5, yaw=None)])
    assert "gate.lava.no_fight_with_lava_behind" in removed_by(reg, unknown_bearing, FIGHT)
    ahead = gate_view(dimension=OW, hazards=[hazard(HazardKind.LAVA, 1.5, yaw=10.0)])
    assert removed_by(reg, ahead, FIGHT) == []
    far = gate_view(dimension=OW, hazards=[hazard(HazardKind.LAVA, 6.0, yaw=180.0)])
    assert removed_by(reg, far, FIGHT) == []


LAVA_TASK = make_spec("nether.walled_bridge", tags=["lava_adjacent"])
FR_HELD = inventory({("minecraft:potion", "fire_resistance"): 1})
FR_NONE = inventory({"minecraft:cobblestone": 64})
FR_ACTIVE = HudState(effects=(EffectReading(effect="minecraft:fire_resistance", remaining_s=170.0),))
NO_EFFECTS = HudState(effects=())


def test_fire_resistance_first_when_held(reg):
    gid = "gate.lava.fire_res_first"
    nether = Dimension.NETHER
    assert gid in removed_by(reg, gate_view(dimension=nether, inventory_snapshot=FR_HELD, hud=NO_EFFECTS), LAVA_TASK)
    assert removed_by(reg, gate_view(dimension=nether, inventory_snapshot=FR_HELD, hud=FR_ACTIVE), LAVA_TASK) == []
    assert removed_by(reg, gate_view(dimension=nether, inventory_snapshot=FR_NONE, hud=NO_EFFECTS), LAVA_TASK) == []
    # effects unread with a potion held -> wait
    assert gid in removed_by(reg, gate_view(dimension=nether, inventory_snapshot=FR_HELD, hud=HudState()), LAVA_TASK)
    # inventory unknown -> fail closed
    assert gid in removed_by(reg, gate_view(dimension=nether, hud=NO_EFFECTS), LAVA_TASK)
    # long and splash variants count
    long_splash = inventory({("minecraft:splash_potion", "long_fire_resistance"): 1})
    assert gid in removed_by(reg, gate_view(dimension=nether, inventory_snapshot=long_splash, hud=NO_EFFECTS), LAVA_TASK)
    # Overworld: not applicable
    assert removed_by(reg, gate_view(dimension=OW, inventory_snapshot=FR_HELD, hud=NO_EFFECTS), LAVA_TASK) == []


# --- digging -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("tag", ["dig_down_1x1", "break_block_underfoot", "break_block_overhead"])
def test_digging_rules_are_absolute(reg, tag):
    spec = make_spec(f"overworld.dig_{tag}", tags=[tag])
    for dim in (OW, Dimension.NETHER, Dimension.END):
        assert removed_by(reg, gate_view(dimension=dim, hazards=[]), spec) != []


def test_staircase_is_not_gated(reg):
    stair = make_spec("overworld.staircase_down", tags=[])
    assert removed_by(reg, gate_view(dimension=OW, hazards=[]), stair) == []


# --- boats ---------------------------------------------------------------------------------------------------------


def test_boat_drops_untrusted_until_validated(reg):
    drop = make_spec("overworld.boat_descent", tags=["boat_drop"])
    planned = {S.EXTRA_BOAT_DROP_PLAN: 20.0}
    d = reg.evaluate(gate_view(dimension=OW, extras=planned), None, [drop], publish=False).decision("gate.boat.untested_drop")
    assert d.active and d.removed == ("overworld.boat_descent",) and d.used_conservative_fact


# --- portal casting -----------------------------------------------------------------------------------------------


def test_scaffold_never_wood_within_reach_of_lava(reg):
    wood = make_spec("portal.place_planks_scaffold", tags=["place_flammable_near_lava"])
    near = gate_view(dimension=OW, hazards=[hazard(HazardKind.LAVA, 4.0)])
    d = reg.evaluate(near, None, [wood], publish=False).decision("gate.portal.scaffold_not_wood")
    assert d.active and d.removed == (wood.name,)
    assert d.fact_statuses.get("player.block_reach_blocks") == "missing"  # conservative fallback reach in use
    far = gate_view(dimension=OW, hazards=[hazard(HazardKind.LAVA, 12.0)])
    assert removed_by(reg, far, wood) == []
    assert "gate.portal.scaffold_not_wood" in removed_by(reg, gate_view(dimension=OW), wood)


def test_water_before_lava_in_the_frame(reg):
    pour = make_spec("portal.pour_lava_cell", tags=["place_lava_frame_cell"])
    gid = "gate.portal.water_before_lava"
    assert gid in removed_by(reg, gate_view(dimension=OW), pour)
    ready = {S.EXTRA_FRAME_CELL: S.FrameCell(water_in_or_beside=True, water_only_below=False)}
    assert removed_by(reg, gate_view(dimension=OW, extras=ready), pour) == []
    below = {S.EXTRA_FRAME_CELL: S.FrameCell(water_in_or_beside=True, water_only_below=True)}
    assert gid in removed_by(reg, gate_view(dimension=OW, extras=below), pour)
    dry = {S.EXTRA_FRAME_CELL: S.FrameCell(water_in_or_beside=False, water_only_below=False)}
    assert gid in removed_by(reg, gate_view(dimension=OW, extras=dry), pour)
    d = reg.evaluate(gate_view(dimension=OW, extras=ready), None, [pour], publish=False).decision(gid)
    assert d.used_conservative_fact  # portal.bucket_cast_order is untested


# --- shelters and banking ---------------------------------------------------------------------------------------------


def test_no_1x1_seal_ins(reg):
    seal = make_spec("survival.seal_1x1", tags=["shelter_1x1"])
    d = reg.evaluate(gate_view(dimension=OW), None, [seal], publish=False).decision("gate.shelter.geometry")
    assert d.active and d.removed == (seal.name,) and d.used_conservative_fact


STORE = make_spec("survival.bank_objectives", tags=["store_irreplaceables"])
HOME = Vec3(10.0, 64.0, 10.0)


def spawn(entry_id="bed-1", wall=1.0, confirmed=True, dim=Dimension.NETHER):
    return coord(CoordKind.BED_SPAWN, dim, HOME, attrs={"confirmed_by_message": confirmed}, entry_id=entry_id, wall=wall)


def chest(**attrs):
    base = {"sealed": True, "near_respawn": True, "respawn_entry_id": "bed-1"}
    base.update(attrs)
    return coord(CoordKind.BANK_CHEST, Dimension.NETHER, Vec3(11.0, 64.0, 10.0), attrs=base, entry_id="chest-1")


def test_irreplaceables_only_into_a_sealed_chest_by_the_active_respawn(reg):
    gid = "gate.bank.sealed_near_respawn_only"
    base = dict(dimension=Dimension.NETHER, position=Vec3(11.0, 64.0, 11.0))
    assert removed_by(reg, gate_view(**base, coords=[spawn(), chest()]), STORE) == []
    assert gid in removed_by(reg, gate_view(**base, coords=[spawn(), chest(sealed=False)]), STORE)
    assert gid in removed_by(reg, gate_view(**base, coords=[spawn(), chest(near_respawn=False)]), STORE)
    assert gid in removed_by(reg, gate_view(**base, coords=[spawn(confirmed=False), chest()]), STORE)
    assert gid in removed_by(reg, gate_view(**base, coords=[spawn()]), STORE)  # no bank chest
    stale_spawn = [spawn("bed-1", wall=1.0), spawn("bed-2", wall=5.0), chest(respawn_entry_id="bed-1")]
    assert gid in removed_by(reg, gate_view(**base, coords=stale_spawn), STORE)
    assert gid in removed_by(reg, gate_view(dimension=Dimension.NETHER, coords=[spawn(), chest()]), STORE)  # position unknown


def test_bank_chest_without_respawn_link_never_passes(reg):
    """A chest banked beside an older respawn (stale near_respawn, no entry id) is not the active bank."""
    gid = "gate.bank.sealed_near_respawn_only"
    old = coord(CoordKind.BED_SPAWN, Dimension.OVERWORLD, Vec3(0, 64, 0), attrs={"confirmed_by_message": True}, entry_id="bed-old", wall=1.0)
    new = coord(CoordKind.BED_SPAWN, Dimension.OVERWORLD, Vec3(500, 64, 500), attrs={"confirmed_by_message": True}, entry_id="bed-new", wall=9.0)
    unlinked = coord(CoordKind.BANK_CHEST, Dimension.OVERWORLD, Vec3(1, 64, 0), attrs={"sealed": True, "near_respawn": True}, entry_id="c")
    view = gate_view(dimension=OW, position=Vec3(1, 64, 1), coords=[old, new, unlinked])
    assert gid in removed_by(reg, view, STORE)
    linked = coord(
        CoordKind.BANK_CHEST,
        Dimension.OVERWORLD,
        Vec3(501, 64, 500),
        attrs={"sealed": True, "near_respawn": True, "respawn_entry_id": "bed-new"},
        entry_id="c2",
    )
    assert removed_by(reg, gate_view(dimension=OW, position=Vec3(501, 64, 501), coords=[old, new, linked]), STORE) == []


# --- golems -------------------------------------------------------------------------------------------------------------


def test_golem_only_from_a_safe_pillar_conservative_height(reg):
    hit = make_spec("overworld.golem_iron", tags=["attack_golem"])
    gid = "gate.golem.pillar_first"
    on = lambda h, before=True, top=True: gate_view(  # noqa: E731
        dimension=OW, extras={S.EXTRA_PILLAR: S.PillarStand(standing_on_top=top, height_blocks=h, built_before_engagement=before)}
    )
    assert removed_by(reg, on(4.0), hit) == []
    assert gid in removed_by(reg, on(3.0), hit)  # 3 is a candidate value; conservative 4 until V13
    assert gid in removed_by(reg, on(5.0, before=False), hit)
    assert gid in removed_by(reg, on(5.0, top=False), hit)
    assert gid in removed_by(reg, gate_view(dimension=OW), hit)
    d = reg.evaluate(on(4.0), None, [hit], publish=False).decision(gid)
    assert d.used_conservative_fact and d.fact_statuses["golem.safe_pillar_height"] == "conflicting"


# --- lava: the F3 block light refutes a close pixel sighting (DECISIONS 2026-10-08 [cleanup] B-4) --------------------


def _lit(light: int | None, *, kind: HazardKind = HazardKind.LAVA, distance: float = 1.5, prov: Any = None) -> Any:
    from rsg.core.observation import F3Readout
    from rsg.core.provenance import Provenance
    from rsg.core.units import Facing
    from rsg.gates.testing import reading

    p = prov or Provenance.PIXEL_DETECTOR
    f3 = F3Readout(xyz=Vec3(0.5, 64.0, 0.5), facing=Facing(0.0, 30.0), dimension=OW, light_block=light)
    return gate_view(dimension=OW, hazards=reading((hazard(kind, distance, yaw=170.0),), p), f3=f3, provenance=p)


def test_a_rose_bush_in_the_dark_no_longer_removes_the_fight(reg):
    from rsg.core.provenance import Provenance

    gid = "gate.lava.no_fight_with_lava_behind"
    assert removed_by(reg, _lit(0), FIGHT) == []  # pixel lava 1.5 b behind, block light 0: refuted
    assert gid in removed_by(reg, _lit(12), FIGHT)  # real lava lights the cell
    assert gid in removed_by(reg, _lit(None), FIGHT)  # light unknown: fail closed
    assert gid in removed_by(reg, _lit(0, kind=HazardKind.UNKNOWN), FIGHT)  # an unclassified hazard is never refuted
    assert gid in removed_by(reg, _lit(0, prov=Provenance.SIM), FIGHT)  # only pixel sightings are refuted
    assert gid in removed_by(reg, _lit(0, distance=None), FIGHT)  # unknown distance: fail closed


def test_lava_within_reach_keeps_far_lava_the_light_rule_cannot_speak_for():
    from rsg.gates.predicates import lava_within_reach

    args = {"reach_blocks": 4.5}
    assert lava_within_reach(_lit(0, distance=1.0), args) is False
    assert lava_within_reach(_lit(12, distance=1.0), args) is True
    assert lava_within_reach(_lit(0, distance=4.0), args) is True  # beyond LAVA_LIGHT_REFUTE_RANGE (2.5 b)
