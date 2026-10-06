"""Pure decision helpers added for the set pieces (no simulator): head aiming for the provoke,
pooled bastion sightings, the corner-filled hunting cell, the chalice stand, the shield facing,
the exit's doorway route, and the new facts and config fields."""

from __future__ import annotations

import pytest

from rsg.core.observation import Detection
from rsg.core.units import BlockPos, Facing, Vec3
from rsg.motor.geometry import Heading
from rsg.skills.nether.bastion import chalice_stand
from rsg.skills.nether.config import NetherConfig
from rsg.skills.nether.endermen import head_offsets
from rsg.skills.nether.exit import doorway_route
from rsg.skills.nether.facts import NetherFacts
from rsg.skills.nether.fortress import shield_facing
from rsg.skills.nether.geometry import two_cell_plan
from rsg.skills.nether.reading import STRUCTURE_BASTION, classify_bastion, pooled_bastion_detection
from rsg.motor.sense import Snapshot


def det(cls: str = "entity.minecraft.enderman", **kw) -> Detection:
    base = dict(cls=cls, confidence=0.9, yaw_offset_deg=0.0, pitch_offset_deg=0.0)
    base.update(kw)
    return Detection(**base)


# --- the provoke aim ------------------------------------------------------------------------------------------------


def test_head_offsets_from_the_box_top():
    # a 2.9-high enderman spanning 290 px: the head (0.25 below the top) is 25 px above the box top + ...
    d = det(bbox_px=(100, 100, 130, 390), center_px=(115.0, 245.0), yaw_offset_deg=3.0, pitch_offset_deg=10.0)
    yo, po = head_offsets(d, 0.1, 2.9)
    assert yo == 3.0
    # head_y = 100 + 290 * 0.25 / 2.9 = 125 px -> 120 px above the centre -> 12 degrees higher
    assert po == pytest.approx(10.0 - 12.0)


def test_head_offsets_from_the_distance_without_a_box():
    d = det(distance_est=10.0, pitch_offset_deg=0.0)
    yo, po = head_offsets(d, 0.1, 2.9)
    assert yo == 0.0 and -8.0 < po < -6.0  # atan(1.2 / 10) above the body centre


def test_head_offsets_unknown():
    assert head_offsets(det(yaw_offset_deg=None), 0.1, 2.9) is None
    assert head_offsets(det(distance_est=None), 0.1, 2.9) is None


# --- pooled bastion sightings ---------------------------------------------------------------------------------------


TYPES = ("bridge", "housing", "treasure", "stables")
COUNTS = {"bridge": 2, "housing": 2, "treasure": 2, "stables": 3}


def bastion(conf: float, *tags: str) -> Detection:
    return det(STRUCTURE_BASTION, confidence=conf, tags=tags, distance_est=56.0)


def test_pooled_sightings_from_separate_viewpoints_raise_the_confidence():
    looks = [bastion(0.2, "rampart_count:2", "bridge") for _ in range(3)]
    where = [Vec3(0.0, 70.0, 0.0), Vec3(20.0, 70.0, 0.0), Vec3(40.0, 70.0, 0.0)]
    pooled = pooled_bastion_detection(looks, positions=where, min_separation=16.0, types=TYPES, rampart_counts=COUNTS)
    assert pooled is not None
    assert pooled.confidence == pytest.approx(1 - 0.8**3)
    assert not classify_bastion([looks[0]], TYPES, COUNTS, min_confidence=0.3).confident
    call = classify_bastion([pooled], TYPES, COUNTS, min_confidence=0.3)
    assert call.confident and call.bastion_type == "bridge"


def test_looks_from_one_viewpoint_are_not_independent():
    """Nine frames of one turn-round repeat the same error: only the best one counts."""
    looks = [bastion(0.15, "bridge") for _ in range(9)]
    here = [Vec3(0.0, 70.0, 0.0)] * 9
    assert pooled_bastion_detection(looks, positions=here, min_separation=16.0).confidence == pytest.approx(0.15)
    # without positions nothing is pooled either
    assert pooled_bastion_detection(looks).confidence == pytest.approx(0.15)
    # two viewpoints 5 blocks apart are still one viewpoint at a 16-block separation
    near = [Vec3(0.0, 70.0, 0.0), Vec3(5.0, 70.0, 0.0)]
    assert pooled_bastion_detection(looks[:2], positions=near, min_separation=16.0).confidence == pytest.approx(0.15)


def test_a_stables_look_wins_over_a_bridge_majority():
    a = bastion(0.25, "rampart_count:3")
    b = bastion(0.4, "rampart_count:2", "bridge")
    c = bastion(0.4, "rampart_count:2", "bridge")
    where = [Vec3(0.0, 70.0, 0.0), Vec3(30.0, 70.0, 0.0), Vec3(60.0, 70.0, 0.0)]
    pooled = pooled_bastion_detection([a, b, c], positions=where, min_separation=16.0, types=TYPES, rampart_counts=COUNTS)
    assert pooled is not None and "rampart_count:3" in pooled.tags and pooled.confidence == pytest.approx(0.25)
    call = classify_bastion([pooled], TYPES, COUNTS, min_confidence=0.2)
    assert call.bastion_type == "stables"  # leave: never a Bridge read out of a majority


def test_disagreeing_looks_stay_undecided():
    a = bastion(0.5, "rampart_count:2")  # housing or treasure
    b = bastion(0.6, "rampart_count:2", "bridge")
    where = [Vec3(0.0, 70.0, 0.0), Vec3(30.0, 70.0, 0.0)]
    pooled = pooled_bastion_detection([a, b], positions=where, min_separation=16.0, types=TYPES, rampart_counts=COUNTS)
    assert pooled is not None and pooled.confidence == pytest.approx(0.6)
    assert not any(t == "bridge" or t.startswith("rampart_count:") for t in pooled.tags)
    call = classify_bastion([pooled], TYPES, COUNTS, min_confidence=0.3)
    assert call.bastion_type == "unknown" and not call.confident
    # a look that shows nothing about the type does not disagree with anything
    c = bastion(0.3)
    pooled = pooled_bastion_detection([b, c], positions=where, min_separation=16.0, types=TYPES, rampart_counts=COUNTS)
    assert "bridge" in pooled.tags
    assert pooled_bastion_detection([det()]) is None
    assert pooled_bastion_detection([bastion(0.99, "bridge")] * 5, positions=[Vec3(i * 50.0, 0.0, 0.0) for i in range(5)], min_separation=16.0).confidence == 0.99


# --- the hunting cell ------------------------------------------------------------------------------------------------


def test_hunting_cell_fills_the_corners_but_not_the_doorway():
    front = BlockPos(0, 64, 0)
    plain = two_cell_plan(front, Heading.EAST, "back", "doorway")
    cell = two_cell_plan(front, Heading.EAST, "back", "doorway", corners=True)
    extra = set(cell.walls) - set(plain.walls)
    # the back column (-1, z 0) and the front column (0, z 0): corners at x -2 and x +1, z +-1
    for y in (64, 65):
        assert {BlockPos(-2, y, -1), BlockPos(-2, y, 1), BlockPos(1, y, -1), BlockPos(1, y, 1)} <= extra
    for c in cell.open:
        assert c not in cell.walls
    assert BlockPos(1, 64, 0) in cell.open and BlockPos(1, 65, 0) in cell.open  # the doorway
    # corners go in before the ring walls beside them at each level (their supports stay visible)
    walls = cell.walls
    assert walls.index(BlockPos(-2, 64, -1)) < walls.index(BlockPos(-2, 64, 0))


# --- the chalice stand ----------------------------------------------------------------------------------------------


def test_chalice_stand_is_the_column_touching_the_cluster():
    cluster = [BlockPos(x, 63, z) for x in range(8, 12) for z in range(-2, 2)]
    stand, away = chalice_stand(cluster, Vec3(0.5, 60.0, 0.5))
    assert away is Heading.WEST
    assert stand.x == pytest.approx(7.5) and stand.z == pytest.approx(0.0)


# --- the shield ------------------------------------------------------------------------------------------------------


def snap_facing(yaw: float, pitch: float = 0.0) -> Snapshot:
    from rsg.core.observation import F3Readout, ObsChannel, Observation, Reading
    from rsg.core.provenance import Provenance
    from rsg.core.stamp import Stamp

    st = Stamp(tick=1, wall=0.0)
    f3 = F3Readout(facing=Facing(yaw, pitch))
    obs = Observation(frame_id=None, body_kind="test", stamp=st, readings={ObsChannel.F3: Reading.ok(f3, provenance=Provenance.SIM, stamp=st, source="t")})
    return Snapshot(obs)


def test_shield_faces_the_charging_blazes():
    blazes = [
        det("entity.minecraft.blaze", yaw_offset_deg=-20.0, pitch_offset_deg=-5.0, distance_est=4.0, tags=("charging",)),
        det("entity.minecraft.blaze", yaw_offset_deg=20.0, pitch_offset_deg=-15.0, distance_est=6.0, tags=("charging",)),
        det("entity.minecraft.blaze", yaw_offset_deg=90.0, pitch_offset_deg=0.0, distance_est=3.0),
    ]
    s = snap_facing(10.0)
    face = shield_facing(s, blazes)
    assert face is not None
    assert face.yaw == pytest.approx(10.0, abs=0.5)  # the mean of -20 and +20 around the facing
    assert face.pitch == pytest.approx(-5.0)  # toward the nearest charging one
    assert shield_facing(s, []) is None


# --- the exit route --------------------------------------------------------------------------------------------------


def test_doorway_route_goes_straight_in_through_the_doorway():
    attrs = {"doorway": [[0, 60, 1], [0, 61, 1]], "axis": "x"}
    out, door, inside = doorway_route(Vec3(0.5, 60.0, 0.5), attrs)
    assert (door.x, door.z) == (0.5, 1.5)
    assert (inside.x, inside.z) == (0.5, 0.5)
    assert (out.x, out.z) == (0.5, 3.5)
    assert doorway_route(Vec3(0.5, 60.0, 0.5), {}) is None
    assert doorway_route(Vec3(0.5, 60.0, 0.5), {"doorway": [[0, 60, 1]]}) is None  # no axis: no route


# --- facts and config ------------------------------------------------------------------------------------------------


def test_new_facts_and_config(full_facts):
    nf = NetherFacts(full_facts)
    assert nf.enderman_health == 40
    assert nf.swings_to_kill(nf.enderman_health, "minecraft:stone_axe") >= 2
    cfg = NetherConfig()
    assert cfg.hide_when_charging == 2 and cfg.seal_window_while_building
    assert cfg.cell_blocks[0] == "minecraft:cobblestone"  # ghast-proof first
    assert "minecraft:netherrack" not in cfg.booth_blocks
    with pytest.raises(Exception):
        NetherConfig(ore_search_rounds=0)
