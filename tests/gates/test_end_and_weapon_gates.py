"""End gates, crystals, the dragon, endermen, pumpkins and swords."""

import random

import pytest

from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension
from rsg.gates import GateRegistry
from rsg.gates import signals as S
from rsg.gates.testing import det, gate_view, make_spec


@pytest.fixture(scope="module")
def reg() -> GateRegistry:
    return GateRegistry(FactBase.load_core())


def removed_by(reg, view, spec) -> list[str]:
    return reg.evaluate(view, None, [spec], publish=False).blocked_by(spec.name)


END = dict(dimension=Dimension.END, phase="dragon")
PERCHED = S.DragonState(mode=S.DragonMode.PERCHED, distance_blocks=4.0, perches_completed=1)
FLYING = S.DragonState(mode=S.DragonMode.FLYING, distance_blocks=60.0, perches_completed=1)


# --- crystals are never punched ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "spec",
    [
        make_spec("endgame.punch_crystal", tags=[]),
        make_spec("endgame.punch_crystal_low", tags=["melee"]),
        make_spec("endgame.crystal_melee", tags=["melee_crystal"]),
    ],
)
def test_crystals_are_never_punched(reg, spec):
    for extras in ({}, {S.EXTRA_DRAGON: PERCHED, S.EXTRA_CRYSTALS_ALIVE: 0}, {S.EXTRA_DRAGON: FLYING}):
        view = gate_view(**END, extras=extras)
        assert "gate.crystal.no_melee" in removed_by(reg, view, spec)


def test_crystal_gate_reports_the_conservative_fact(reg):
    d = reg.evaluate(gate_view(**END), None, [], publish=False).decision("gate.crystal.no_melee")
    assert d.active and d.used_conservative_fact and d.fact_statuses["end_crystal.melee_outcome"] == "conflicting"


def test_shooting_crystals_is_not_gated_by_the_melee_gate(reg):
    shoot = make_spec("endgame.shoot_crystals", tags=[])
    assert removed_by(reg, gate_view(**END), shoot) == []


# --- swords: never offered anywhere -----------------------------------------------------------------------


SWORD_SPECS = [
    make_spec("overworld.craft_sword_stone", tags=[]),
    make_spec("survival.equip_sword", tags=[]),
    make_spec("nether.fight_with_blade", tags=["sword", "melee"]),
]


@pytest.mark.parametrize("dim", [Dimension.OVERWORLD, Dimension.NETHER, Dimension.END, None])
def test_no_sword_in_any_dimension(reg, dim):
    view = gate_view(dimension=dim) if dim else gate_view()
    for spec in SWORD_SPECS:
        assert "gate.weapon.no_sword" in removed_by(reg, view, spec), spec.name


def test_axe_is_not_a_sword(reg):
    axe = make_spec("overworld.craft_stone_axe", tags=[])
    assert removed_by(reg, gate_view(dimension=Dimension.OVERWORLD), axe) == []


# --- the dragon -------------------------------------------------------------------------------------------


ATTACK = make_spec("endgame.perched_axe_head", tags=["attack_dragon"], phases=["dragon"])


def test_attack_dragon_only_when_perched_and_crystals_down(reg):
    ok = gate_view(**END, extras={S.EXTRA_DRAGON: PERCHED, S.EXTRA_CRYSTALS_ALIVE: 0})
    assert removed_by(reg, ok, ATTACK) == []
    for extras in (
        {S.EXTRA_DRAGON: PERCHED, S.EXTRA_CRYSTALS_ALIVE: 1},
        {S.EXTRA_DRAGON: FLYING, S.EXTRA_CRYSTALS_ALIVE: 0},
        {S.EXTRA_DRAGON: PERCHED},
        {S.EXTRA_CRYSTALS_ALIVE: 0},
    ):
        assert "gate.dragon.perched_only" in removed_by(reg, gate_view(**END, extras=extras), ATTACK)


def test_first_perch_must_be_spent_in_the_open(reg):
    hide = make_spec("endgame.enter_fountain", tags=["enter_fountain"])
    before = gate_view(**END)
    assert "gate.dragon.first_perch_in_open" in removed_by(reg, before, hide)
    during = gate_view(**END, extras={S.EXTRA_DRAGON: S.DragonState(mode=S.DragonMode.PERCHED, perches_completed=0)})
    assert "gate.dragon.first_perch_in_open" in removed_by(reg, during, hide)
    milestone_only_perched = gate_view(**END, reached=[S.MS_FIRST_PERCH], extras={S.EXTRA_DRAGON: {"mode": "perched"}})
    assert "gate.dragon.first_perch_in_open" in removed_by(reg, milestone_only_perched, hide)
    after = gate_view(**END, extras={S.EXTRA_DRAGON: FLYING})
    assert removed_by(reg, after, hide) == []
    after_milestone = gate_view(**END, reached=[S.MS_FIRST_PERCH], extras={S.EXTRA_DRAGON: {"mode": "flying"}})
    assert removed_by(reg, after_milestone, hide) == []


def test_never_jump_near_the_dragon(reg):
    jump = make_spec("endgame.jump_crit", tags=["jump_attack"])
    near = gate_view(**END, extras={S.EXTRA_DRAGON: PERCHED})
    assert "gate.dragon.never_jump_near" in removed_by(reg, near, jump)
    unknown = gate_view(**END)
    assert "gate.dragon.never_jump_near" in removed_by(reg, unknown, jump)
    seen_close = gate_view(**END, detections=[det("hitbox.dragon.head", None, tags=["perched"])])
    assert "gate.dragon.never_jump_near" in removed_by(reg, seen_close, jump)
    far = gate_view(**END, extras={S.EXTRA_DRAGON: FLYING})
    assert removed_by(reg, far, jump) == []
    far_seen = gate_view(**END, detections=[det("entity.minecraft.ender_dragon", 80.0)])
    assert removed_by(reg, far_seen, jump) == []


def test_never_on_a_pillar_while_the_dragon_flies_except_caged_with_water(reg):
    climb = make_spec("endgame.pillar_up", tags=["climb_pillar"])
    caged = make_spec("endgame.caged_crystal", tags=["climb_pillar", "stand_on_pillar"])
    flying = dict(**END, extras={S.EXTRA_DRAGON: FLYING})
    assert "gate.dragon.never_on_pillar_while_flying" in removed_by(reg, gate_view(**flying), climb)
    assert "gate.dragon.never_on_pillar_while_flying" in removed_by(reg, gate_view(**flying), caged)
    water = gate_view(**END, extras={S.EXTRA_DRAGON: FLYING, S.EXTRA_PILLAR_CLIMB: S.PillarClimb(water_at_base=True)})
    assert removed_by(reg, water, caged) == []
    assert "gate.dragon.never_on_pillar_while_flying" in removed_by(reg, water, climb)  # exception is caged only
    dry = gate_view(**END, extras={S.EXTRA_DRAGON: FLYING, S.EXTRA_PILLAR_CLIMB: S.PillarClimb(water_at_base=False)})
    assert "gate.dragon.never_on_pillar_while_flying" in removed_by(reg, dry, caged)
    perched = gate_view(**END, extras={S.EXTRA_DRAGON: PERCHED})
    assert removed_by(reg, perched, climb) == []
    dead = gate_view(**END, reached=[S.MS_DRAGON_KILLED])
    assert removed_by(reg, dead, climb) == []


def test_never_pearl_in_the_end(reg):
    pearl = make_spec("endgame.pearl_to_island", tags=["pearl_throw"])
    assert "gate.end.never_pearl_over_void" in removed_by(reg, gate_view(dimension=Dimension.END), pearl)
    assert removed_by(reg, gate_view(dimension=Dimension.NETHER), pearl) == []
    assert "gate.end.never_pearl_over_void" in removed_by(reg, gate_view(), pearl)  # unknown dimension


def test_inside_pillar_ring_after_arrival(reg):
    bridge = make_spec("endgame.end_bridge_west", tags=["leave_pillar_ring"])
    arriving = gate_view(dimension=Dimension.END, phase="end_arrival")
    assert removed_by(reg, arriving, bridge) == []
    arrived = gate_view(dimension=Dimension.END, phase="end_arrival", reached=[S.MS_END_INSIDE_RING])
    assert "gate.end.inside_pillar_ring" in removed_by(reg, arrived, bridge)
    assert "gate.end.inside_pillar_ring" in removed_by(reg, gate_view(**END), bridge)


def test_camera_down_while_moving_in_the_end(reg):
    scan = make_spec("endgame.walk_scanning", tags=["look_horizon_move"])
    assert "gate.end.camera_down_while_moving" in removed_by(reg, gate_view(**END), scan)
    aiming = gate_view(**END, extras={S.EXTRA_AIM_TARGET: S.AimTarget.END_CRYSTAL})
    assert removed_by(reg, aiming, scan) == []
    not_aiming = gate_view(**END, extras={S.EXTRA_AIM_TARGET: "none"})
    assert "gate.end.camera_down_while_moving" in removed_by(reg, not_aiming, scan)
    assert removed_by(reg, gate_view(dimension=Dimension.OVERWORLD), scan) == []


def test_never_look_at_an_enderman_head_except_from_a_two_high_cell(reg):
    look = make_spec("survival.look_around", tags=["look_at_enderman"])
    hunt = make_spec("nether.enderman_cell_hunt", tags=["look_at_enderman", "melee"])
    em = [det("entity.minecraft.enderman", 20.0)]
    view = gate_view(dimension=Dimension.NETHER, detections=em)
    assert "gate.enderman.never_look_at_head" in removed_by(reg, view, look)
    assert "gate.enderman.never_look_at_head" in removed_by(reg, view, hunt)
    cell = S.Enclosure(walled_in=False, roofed=True, interior_height_blocks=2.0)
    in_cell = gate_view(dimension=Dimension.NETHER, detections=em, extras={S.EXTRA_ENCLOSURE: cell})
    assert "gate.enderman.never_look_at_head" not in removed_by(reg, in_cell, hunt)
    assert "gate.enderman.never_look_at_head" in removed_by(reg, in_cell, look)
    tall = S.Enclosure(walled_in=False, roofed=True, interior_height_blocks=3.0)  # >= enderman height 2.9
    assert "gate.enderman.never_look_at_head" in removed_by(
        reg, gate_view(dimension=Dimension.NETHER, detections=em, extras={S.EXTRA_ENCLOSURE: tall}), hunt
    )
    open_cell = S.Enclosure(walled_in=False, roofed=False, interior_height_blocks=2.0)
    assert "gate.enderman.never_look_at_head" in removed_by(
        reg, gate_view(dimension=Dimension.NETHER, detections=em, extras={S.EXTRA_ENCLOSURE: open_cell}), hunt
    )
    beyond_range = gate_view(dimension=Dimension.NETHER, detections=[det("entity.minecraft.enderman", 70.0)])
    assert removed_by(reg, beyond_range, look) == []
    nobody = gate_view(dimension=Dimension.NETHER, detections=[])
    assert removed_by(reg, nobody, look) == []


def test_pumpkin_never_worn(reg):
    wear = make_spec("endgame.wear_pumpkin", tags=["wear_pumpkin"])
    for dim in (Dimension.OVERWORLD, Dimension.END):
        assert "gate.pumpkin.never_wear" in removed_by(reg, gate_view(dimension=dim), wear)


def test_random_views_never_offer_a_sword_or_a_crystal_punch(reg):
    rng = random.Random(1161)
    banned = [*SWORD_SPECS, make_spec("endgame.punch_crystal", tags=["melee_crystal"])]
    for _ in range(200):
        extras = {}
        if rng.random() < 0.5:
            extras[S.EXTRA_DRAGON] = rng.choice([PERCHED, FLYING])
        if rng.random() < 0.5:
            extras[S.EXTRA_CRYSTALS_ALIVE] = rng.randint(0, 10)
        view = gate_view(dimension=Dimension.END, extras=extras, reached=rng.sample(
            [S.MS_CRYSTALS_CLEARED, S.MS_FIRST_PERCH, S.MS_END_INSIDE_RING], rng.randint(0, 3)))
        ev = reg.evaluate(view, None, banned, publish=False)
        assert ev.allowed == ()
