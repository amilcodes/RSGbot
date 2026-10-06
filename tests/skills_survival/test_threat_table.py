"""The threat-response decision table: every row, the fail-safe rules and the never-fight rules."""

import pytest

from rsg.core.units import Dimension
from rsg.skills.survival.checksix import LocStatus
from rsg.skills.survival.terrain import TerrainKind
from rsg.skills.survival.threat_table import FIGHTABLE_MELEE, REFUSED_TARGETS, Act, Situation, decide

L = LocStatus.LOCALISED

BASE = dict(
    mob_class="zombie",
    threat_kind="melee",
    severity="presence",
    loc=L,
    bearing=180.0,
    distance=6.0,
    count=1,
    engaged=0,
    health=20.0,
    hunger=20,
    dimension=Dimension.OVERWORLD,
    night=False,
    terrain=TerrainKind.CAVE,
    near_lava=False,
    edge=False,
    detections_known=True,
    has_shield=True,
    has_axe=True,
    blocks=32,
    easy=True,
    axe_damage=9.0,
)


def sit(**kw):
    return Situation(**{**BASE, **kw})


def row(**kw):
    p = decide(sit(**kw))
    return p.row, p.act


def test_t0_f3_unknown_holds():
    assert row(f3_known=False) == ("T0", Act.HOLD)


def test_t1_creeper_by_hiss_class_or_distance():
    assert row(creeper_hissing=True, mob_class="zombie") == ("T1", Act.CREEPER)
    assert row(mob_class="creeper") == ("T1", Act.CREEPER)
    assert row(creeper_distance=5.0) == ("T1", Act.CREEPER)
    assert row(creeper_distance=12.0)[0] != "T1"


def test_t2_enderman():
    assert row(mob_class="enderman") == ("T2", Act.ENDERMAN)
    assert row(enderman_provoked=True) == ("T2", Act.ENDERMAN)


@pytest.mark.parametrize(
    "kw",
    [
        {"force_seal": True},
        {"health": None},
        {"detections_known": False, "loc": LocStatus.UNLOCALISED},
        {"detections_known": False, "loc": LocStatus.BEARING_ONLY},
    ],
)
def test_t3_fail_safe_seals(kw):
    p = decide(sit(**kw))
    assert (p.row, p.act) == ("T3", Act.SEAL) and p.forbid_fight and p.follow_up is None


def test_unknown_detections_never_fight_even_for_a_lone_zombie():
    for cls in sorted(FIGHTABLE_MELEE):
        p = decide(sit(mob_class=cls, detections_known=False, loc=LocStatus.UNLOCALISED))
        assert p.act is Act.SEAL and p.follow_up is None


@pytest.mark.parametrize("cls,row_id,act", [("piglin", "T6", Act.PIGLIN), ("zombified_piglin", "T7", Act.ZOMBIFIED_PIGLIN), ("hoglin", "T8", Act.HOGLIN), ("zoglin", "T8", Act.HOGLIN)])
def test_unknown_detections_heard_neutral_or_hoglin_take_their_own_no_fight_row(cls, row_id, act):
    """Blind, a heard angry piglin or hoglin gets its own row (gold on, plug, fungus, the shield), never the
    generic box beside it; those rows never fight."""
    p = decide(sit(mob_class=cls, detections_known=False, loc=LocStatus.UNLOCALISED, terrain=TerrainKind.OPEN))
    assert (p.row, p.act) == (row_id, act) and p.forbid_fight and p.follow_up is None
    # low health still breaks contact first
    assert decide(sit(mob_class=cls, detections_known=False, loc=LocStatus.UNLOCALISED, health=6.0)).row == "T4"


def test_t4_low_health_or_contact_with_two():
    assert row(health=8.0) == ("T4", Act.BREAK_CONTACT_SEAL)
    assert row(contact=True, count=2) == ("T4", Act.BREAK_CONTACT_SEAL)
    assert row(contact=True, count=1)[0] != "T4"


@pytest.mark.parametrize("kw", [{"near_lava": True}, {"edge": True}, {"near_lava": None}, {"edge": None}])
def test_t5_hazards_or_unknown_hazards_never_fight(kw):
    p = decide(sit(**kw))
    assert (p.row, p.act) == ("T5", Act.HAZARD_WALL) and p.forbid_fight
    p = decide(sit(mob_class="magma_cube", **kw))
    assert p.act is Act.HAZARD_WALL


def test_t5_does_not_preempt_a_tunnel_plug():
    p = decide(sit(near_lava=None, terrain=TerrainKind.TUNNEL_1W, axis_yaw=0.0, bearing=180.0))
    assert p.act is Act.TUNNEL_PLUG


def test_t6_t7_neutral_mobs_are_never_fought():
    for cls, row_id, act in (("piglin", "T6", Act.PIGLIN), ("zombified_piglin", "T7", Act.ZOMBIFIED_PIGLIN)):
        p = decide(sit(mob_class=cls, dimension=Dimension.NETHER))
        assert (p.row, p.act) == (row_id, act) and p.follow_up is None and p.forbid_fight


def test_t8_hoglin_and_zoglin():
    assert row(mob_class="hoglin", dimension=Dimension.NETHER) == ("T8", Act.HOGLIN)
    assert row(mob_class="zoglin", dimension=Dimension.NETHER) == ("T8", Act.HOGLIN)


def test_t9_t10():
    assert row(mob_class="wither_skeleton", dimension=Dimension.NETHER) == ("T9", Act.WITHER_SKELETON)
    assert row(mob_class="witch") == ("T10", Act.WITCH)


def test_t11_shooters_get_cover_never_a_chase():
    p = decide(sit(mob_class="skeleton", threat_kind="ranged"))
    assert (p.row, p.act) == ("T11", Act.SHOOTER) and p.follow_up is None and p.forbid_fight
    assert row(mob_class="stray", threat_kind="ranged")[0] == "T11"
    assert row(mob_class="drowned", threat_kind="ranged")[0] == "T11"
    assert row(mob_class="drowned", threat_kind="melee")[0] == "T13"  # a drowned without a trident is a zombie


def test_t12_tunnel_plug_toward_the_axis():
    assert row(terrain=TerrainKind.TUNNEL_1W, axis_yaw=0.0, bearing=170.0) == ("T12", Act.TUNNEL_PLUG)
    assert row(terrain=TerrainKind.TUNNEL_1W, axis_yaw=0.0, bearing=170.0, distance=None, loc=LocStatus.BEARING_ONLY) == ("T12", Act.TUNNEL_PLUG)
    # too close to plug the cell it stands in: the fight row decides
    assert row(terrain=TerrainKind.TUNNEL_1W, axis_yaw=0.0, bearing=170.0, distance=1.5)[0] == "T13"
    # off the axis (heard through rock)
    assert row(terrain=TerrainKind.TUNNEL_1W, axis_yaw=0.0, bearing=90.0)[0] != "T12"


def test_t13_single_fightable_melee():
    p = decide(sit())
    assert (p.row, p.act) == ("T13", Act.FIGHT)
    assert p.follow_up == ("survival.fight_threat", {"target_cls": "zombie", "bearing": 180.0, "distance": 6.0, "approach": "hold"})
    assert p.fallback == ("survival.threat_response", {"forbid_fight": True, "force_seal": True})
    for kw in ({"has_axe": False}, {"loc": LocStatus.BEARING_ONLY}, {"engaged": 2}, {"forbid_fight": True}, {"has_shield": False}, {"easy": None}, {"easy": False}):
        assert decide(sit(**kw)).act is not Act.FIGHT, kw


def test_t13_needs_the_shield_and_a_known_easy_difficulty():
    """Every fight is behind the shield and budgets Easy damage: no shield, or a difficulty not known to be
    Easy, seals instead."""
    assert decide(sit(has_shield=False)).act is Act.SEAL
    assert decide(sit(easy=None)).act is Act.SEAL


def test_silverfish_only_with_a_one_blow_axe_and_cubes_never():
    assert decide(sit(mob_class="silverfish", axe_damage=9.0)).act is Act.FIGHT  # stone axe and better: 9 >= 8
    assert decide(sit(mob_class="silverfish", axe_damage=7.0)).act is not Act.FIGHT  # wooden or golden: a survivor wakes the others
    for cls in ("magma_cube", "slime"):
        assert cls not in FIGHTABLE_MELEE
        assert decide(sit(mob_class=cls)).follow_up is None  # they split: a wall or a pocket, never a fight


def test_t14_pillar_against_several_melee_mobs_in_the_overworld():
    assert decide(sit(count=2, easy=None)).act is Act.SEAL
    p = decide(sit(count=2))
    assert (p.row, p.act) == ("T14", Act.PILLAR_FIGHT) and p.follow_up[0] == "survival.pillar_fight"
    assert decide(sit(count=2, blocks=1)).act is Act.SEAL
    assert decide(sit(count=2, mob_class="spider")).act is Act.SEAL  # spiders climb pillars
    assert decide(sit(count=2, dimension=Dimension.NETHER)).act is Act.SEAL


def test_t15_heard_through_walls():
    assert row(loc=LocStatus.UNLOCALISED, count=0, bearing=None, distance=None, cleared_all=True) == ("T15", Act.NOTHING)
    assert row(loc=LocStatus.UNLOCALISED, count=0, contact=True, bearing=None, distance=None, cleared_all=True)[0] == "T16"


def test_t15_needs_every_direction_cleared_not_a_spent_step_budget():
    """The look-around ran out of steps with directions still unchecked: nothing was seen, but it was not
    looked for everywhere. That is not "heard through the walls" (which opens a quiet window): seal."""
    p = decide(sit(loc=LocStatus.UNLOCALISED, count=0, bearing=None, distance=None, cleared_all=False))
    assert (p.row, p.act) == ("T16", Act.SEAL)


def test_t16_default_is_seal():
    assert row(mob_class=None, loc=LocStatus.BEARING_ONLY, distance=None) == ("T16", Act.SEAL)


def test_refused_targets_are_never_handed_to_a_fight():
    for cls in sorted(REFUSED_TARGETS):
        for kw in ({}, {"count": 2}, {"terrain": TerrainKind.OPEN}):
            p = decide(sit(mob_class=cls, **kw))
            assert p.follow_up is None or p.follow_up[0] != "survival.fight_threat" or cls in ("skeleton",), (cls, p)


def test_t3s_a_reoffered_bare_hit_is_no_threat():
    """I1 (live, 2026-10-07): one hit cue re-run three times, 120 s each."""
    p = decide(sit(mob_class=None, detections_known=False, loc=LocStatus.UNLOCALISED, stale_hit=True))
    assert (p.row, p.act) == ("T3s", Act.NOTHING) and p.follow_up is None


@pytest.mark.parametrize("kw", [{"mob_class": "zombie"}, {"health": None}, {"force_seal": True}, {"creeper_hissing": True}])
def test_t3s_never_for_a_class_unknown_health_a_forced_seal_or_a_creeper(kw):
    p = decide(sit(**{"mob_class": None, "detections_known": False, "loc": LocStatus.UNLOCALISED, "stale_hit": True, **kw}))
    assert p.row != "T3s"
