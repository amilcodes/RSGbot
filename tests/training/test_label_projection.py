"""Teacher state schema and label projection math on a synthetic camera."""

import math

import pytest
from pydantic import ValidationError

from rsg.core.knowledge import Fact, FactBase
from rsg.core.provenance import Provenance
from rsg.core.units import Dimension, Vec3
from rsg.perception.detector.camera import AABB, CameraModel
from rsg.training.label_projection import (
    LOS_CHECKED_TAG,
    LabelClassPolicy,
    LabelProjector,
    ProjectionSettings,
    VoxelOcclusion,
    cells_aabb,
    los_filter,
    merge_cells,
    obsidian_frame_cells,
    player_eye_height,
)
from rsg.training.teacher import TeacherBlock, TeacherEntity, TeacherState

W, H, FOV = 640, 360, 70.0
CAM = CameraModel(W, H, FOV)
EYE = (0.0, 65.0, 0.0)
GEOM = ProjectionSettings(require_visibility=False)  # pure geometry tests: keep labels of unknown visibility


def _fact(fid: str, value: float) -> Fact:
    return Fact(id=fid, title=fid, value=value, version="1.16.1", source_url="https://example.org/test-fixture", status="cited")


def _state(entities=(), blocks=(), facing=(0.0, 0.0), **kw) -> TeacherState:
    kw.setdefault("eye", EYE)
    return TeacherState(provenance=Provenance.PRIVILEGED, facing=facing, entities=tuple(entities), blocks=tuple(blocks), **kw)


def _blaze(ref: str, x: float, y: float, z: float) -> TeacherEntity:
    return TeacherEntity(ref=ref, type_id="minecraft:blaze", pos=(x, y, z), aabb=(x - 0.3, y, z - 0.3, x + 0.3, y + 1.8, z + 0.3))


# --- teacher schema -----------------------------------------------------------------------------------------


def test_teacher_state_refuses_pixel_provenance():
    for bad in (Provenance.PIXEL_HUD, Provenance.PIXEL_DETECTOR, Provenance.LEDGER, Provenance.ASSUMED):
        with pytest.raises(ValidationError):
            TeacherState(provenance=bad)
    for good in (Provenance.PRIVILEGED, Provenance.STATE_LOS, Provenance.SIM):
        TeacherState(provenance=good)


def test_teacher_state_validation():
    with pytest.raises(ValidationError):
        _state(entities=[_blaze("a", 0, 64, 5), _blaze("a", 1, 64, 5)])
    with pytest.raises(ValidationError):
        TeacherEntity(ref="x", type_id="Blaze")
    with pytest.raises(ValidationError):
        TeacherEntity(ref="x", type_id="minecraft:blaze", aabb=(1, 0, 0, 0, 1, 1))
    with pytest.raises(ValidationError):
        TeacherState(provenance=Provenance.SIM, feet=(1.0, 2.0))
    s = TeacherState(provenance=Provenance.SIM, facing=(270.0, 10.0))
    assert s.facing == (-90.0, 10.0)  # normalised to (-180, 180]


def test_from_practice_snapshot_parses_and_keeps_unknowns_none():
    snap = {
        "server_tick": 4000,
        "player": {"dimension": "minecraft:the_nether", "pos": [1.5, 70.0, -3.5], "eye_pos": [1.5, 71.62, -3.5], "yaw": 90.0, "pitch": 5.0, "sneaking": False, "health": 18.0, "food": 17, "new_field": 1},
        "world": {"server_tick": 4000},
        "entities": [
            {"id": 7, "uuid": "u-7", "type": "minecraft:piglin", "pos": [5, 70, 0], "aabb": [4.7, 70, -0.3, 5.3, 71.95, 0.3], "attrs": {"baby": False}},
            {"id": 8, "type": None},
        ],
        "dragon": None,
    }
    st = TeacherState.from_practice_snapshot(snap)
    assert st.provenance is Provenance.PRIVILEGED
    assert st.tick == 4000 and st.dimension is Dimension.NETHER
    assert st.eye == (1.5, 71.62, -3.5) and st.facing == (90.0, 5.0)
    assert len(st.entities) == 1 and st.entities[0].ref == "u-7"
    empty = TeacherState.from_practice_snapshot({})
    assert empty.feet is None and empty.facing is None and empty.health is None and empty.entities == ()


# --- projection --------------------------------------------------------------------------------------------


def test_entity_straight_ahead_projects_to_exact_box():
    st = _state(entities=[_blaze("b1", 0.0, 64.0, 10.0)])
    labels = LabelProjector(CAM, settings=GEOM).project(st, frame_id=3)
    assert len(labels) == 1
    lab = labels[0]
    f = CAM.focal_px
    near = 10.0 - 0.3  # the near face gives the extreme extents
    x0, y0, x1, y1 = lab.bbox_px
    assert x0 == pytest.approx(W / 2 - f * 0.3 / near, abs=1e-6)
    assert x1 == pytest.approx(W / 2 + f * 0.3 / near, abs=1e-6)
    assert y0 == pytest.approx(H / 2 - f * (65.8 - 65.0) / near, abs=1e-6)
    assert y1 == pytest.approx(H / 2 + f * (65.0 - 64.0) / near, abs=1e-6)
    assert lab.cls == "entity.minecraft.blaze" and lab.frame_id == 3
    assert lab.provenance is Provenance.PRIVILEGED and lab.entity_ref == "b1"
    assert lab.vfov_deg == FOV and lab.image_size == (W, H) and not lab.truncated
    assert lab.distance == pytest.approx(math.dist(EYE, (0.0, 64.9, 10.0)))


def test_right_hand_side_and_behind_camera():
    # facing south (+Z): the player's right hand is west (-X)
    st = _state(entities=[_blaze("w", -3.0, 64.0, 10.0), _blaze("e", 3.0, 64.0, 10.0), _blaze("behind", 0.0, 64.0, -10.0)])
    labels = {lb.entity_ref: lb for lb in LabelProjector(CAM, settings=GEOM).project(st, frame_id=0)}
    assert set(labels) == {"w", "e"}
    assert labels["w"].normalized_xywh()[0] > 0.5 > labels["e"].normalized_xywh()[0]


def test_facing_west_sees_entity_at_negative_x():
    st = _state(entities=[_blaze("w", -10.0, 64.0, 0.0)], facing=(90.0, 0.0))
    (lab,) = LabelProjector(CAM, settings=GEOM).project(st, frame_id=0)
    cx, _, _, _ = lab.normalized_xywh()
    assert cx == pytest.approx(0.5, abs=1e-6)


def test_pitch_down_moves_box_up_the_screen():
    st0 = _state(entities=[_blaze("a", 0.0, 64.0, 10.0)])
    st1 = _state(entities=[_blaze("a", 0.0, 64.0, 10.0)], facing=(0.0, 20.0))
    y_level = LabelProjector(CAM, settings=GEOM).project(st0, frame_id=0)[0].normalized_xywh()[1]
    y_down = LabelProjector(CAM, settings=GEOM).project(st1, frame_id=0)[0].normalized_xywh()[1]
    assert y_down < y_level


def test_edge_boxes_are_clipped_and_marked_truncated():
    st = _state(entities=[_blaze("edge", -12.3, 64.0, 10.0)])
    (lab,) = LabelProjector(CAM, settings=GEOM).project(st, frame_id=0)
    assert lab.truncated and lab.bbox_px[2] == pytest.approx(W)


def test_unknown_pose_gives_no_labels_and_eye_from_facts():
    st = TeacherState(provenance=Provenance.SIM, feet=(0.0, 64.0, 0.0), facing=(0.0, 0.0), sneaking=False, entities=(_blaze("a", 0, 64, 10),))
    pf = LabelProjector(CAM, settings=GEOM).project_frame(st, frame_id=0)
    assert pf.labels == () and not pf.labelled and pf.reason == "pose_unknown"  # no eye-height fact -> no guess
    # the ids of the shared EntitySizeTable (M05): entity.player.sneak_eye_height, plus the aliases
    facts = FactBase([_fact("entity.player.eye_height", 1.62), _fact("entity.player.sneak_eye_height", 1.27)])
    p = LabelProjector(CAM, facts=facts, settings=GEOM)
    assert p.eye_position(st) == Vec3(0.0, 65.62, 0.0)
    sneaking = st.model_copy(update={"sneaking": True})
    assert p.eye_position(sneaking) == Vec3(0.0, 65.27, 0.0)
    assert p.eye_position(st.model_copy(update={"sneaking": None})) is None  # unknown sneaking is not guessed
    assert len(p.project(st, frame_id=0)) == 1
    aliases = FactBase([_fact("player.eye_height", 1.62), _fact("player.eye_height_sneaking", 1.27)])
    assert player_eye_height(aliases, False) == 1.62 and player_eye_height(aliases, True) == 1.27
    assert player_eye_height(FactBase([_fact("player.eye_height", 1.62)]), True) is None  # never the standing value
    assert LabelProjector(CAM, facts=facts).project(TeacherState(provenance=Provenance.SIM, eye=EYE), frame_id=0) == []


def test_entity_box_from_size_facts_when_no_aabb():
    facts = FactBase([_fact("entity.enderman.width", 0.6), _fact("entity.enderman.height", 2.9)])
    ent = TeacherEntity(ref="e", type_id="minecraft:enderman", pos=(0.0, 64.0, 10.0))
    box = LabelProjector(CAM, facts=facts).entity_box(ent)
    assert box is not None and box.hi.y == pytest.approx(66.9)
    # M01's minecraft-data shape: one dict fact per entity
    dict_facts = FactBase([Fact(id="entity.blaze", title="blaze", value={"width": 0.6, "height": 1.8}, version="1.16.1",
                                source_url="https://example.org/test-fixture", status="cited")])
    blaze = TeacherEntity(ref="b", type_id="minecraft:blaze", pos=(0.0, 64.0, 10.0))
    bbox = LabelProjector(CAM, facts=dict_facts).entity_box(blaze)
    assert bbox is not None and bbox.hi.y == pytest.approx(65.8)
    assert LabelProjector(CAM, settings=GEOM).entity_box(ent) is None
    pf = LabelProjector(CAM, settings=GEOM).project_frame(_state(entities=[ent]), frame_id=0)
    assert not pf.labelled and pf.reason == "size_unknown"  # an unlabelled object makes the frame incomplete


def test_class_policy():
    pol = LabelClassPolicy()
    assert pol.entity_cls(TeacherEntity(ref="1", type_id="minecraft:eye_of_ender")) == "eye_of_ender"
    assert pol.entity_cls(TeacherEntity(ref="2", type_id="minecraft:player")) is None
    assert pol.entity_cls(TeacherEntity(ref="3", type_id="minecraft:item", attrs={"item": "minecraft:ender_pearl"})) == "item.minecraft.ender_pearl"
    assert pol.entity_cls(TeacherEntity(ref="4", type_id="minecraft:item")) is None
    assert pol.block_cls(TeacherBlock(pos=(0, 0, 0), block_id="minecraft:lava")) == "hazard.lava"
    assert pol.block_cls(TeacherBlock(pos=(0, 0, 0), block_id="minecraft:red_bed")) == "block.bed"  # the mod's name
    assert pol.block_cls(TeacherBlock(pos=(0, 0, 0), block_id="minecraft:barrel")) == "block.minecraft.barrel"
    assert pol.block_cls(TeacherBlock(pos=(0, 0, 0), block_id="minecraft:magma_block")) == "hazard.magma"
    assert pol.block_cls(TeacherBlock(pos=(0, 0, 0), block_id="minecraft:soul_fire")) == "hazard.fire"
    assert pol.block_cls(TeacherBlock(pos=(0, 0, 0), block_id="minecraft:stone")) is None
    assert pol.block_cls(TeacherBlock(pos=(0, 0, 0), block_id="minecraft:obsidian")) is None  # only as a portal frame
    assert pol.block_cls(TeacherBlock(pos=(0, 0, 0), block_id="minecraft:gold_block")) is None  # not in the mod's vocabulary
    assert LabelClassPolicy(extra_block_classes={"minecraft:gold_block": "block.minecraft.gold_block"}).block_cls(
        TeacherBlock(pos=(0, 0, 0), block_id="minecraft:gold_block")) == "block.minecraft.gold_block"
    assert pol.entity_cls(TeacherEntity(ref="6", type_id="minecraft:experience_orb")) is None  # null in the mod's table
    assert pol.entity_cls(TeacherEntity(ref="7", type_id="minecraft:area_effect_cloud")) is None
    assert pol.entity_cls(TeacherEntity(ref="8", type_id="minecraft:area_effect_cloud", attrs={"particle": "minecraft:dragon_breath"})) == "hazard.dragon_breath"
    assert pol.entity_cls(TeacherEntity(ref="9", type_id="minecraft:end_crystal")) == "entity.minecraft.end_crystal"
    only = LabelClassPolicy(include_entities=frozenset({"minecraft:blaze"}))
    assert only.entity_cls(TeacherEntity(ref="5", type_id="minecraft:ghast")) is None


def test_block_merging_into_components_and_tiles():
    groups = merge_cells([(0, 0, 0), (1, 0, 0), (2, 0, 0), (10, 0, 0)], max_extent=8)
    assert sorted(len(g) for g in groups) == [1, 3]
    tiles = merge_cells([(x, 0, 0) for x in range(20)], max_extent=8)
    assert [len(t) for t in tiles] == [8, 8, 4]
    box = cells_aabb([(0, 0, 0), (2, 1, 0)])
    assert (box.lo, box.hi) == (Vec3(0, 0, 0), Vec3(3, 2, 1))


def test_lava_pool_merges_into_one_label():
    pool = [TeacherBlock(pos=(x, 60, z), block_id="minecraft:lava", attrs={"source": True}) for x in range(-1, 2) for z in range(8, 11)]
    labels = LabelProjector(CAM, settings=GEOM).project(_state(blocks=pool, facing=(0.0, 30.0)), frame_id=0)
    assert len(labels) == 1 and labels[0].cls == "hazard.lava" and labels[0].tags == ("source",)
    unmerged = LabelProjector(CAM, settings=ProjectionSettings(merge_blocks=False, require_visibility=False)).project(_state(blocks=pool, facing=(0.0, 30.0)), frame_id=0)
    assert len(unmerged) == 9


def test_voxel_occlusion_ray_traversal():
    occ = VoxelOcclusion([(0, 65, 5)])
    assert occ.segment_blocked(Vec3(0.5, 65.5, 0.5), Vec3(0.5, 65.5, 9.5))
    assert not occ.segment_blocked(Vec3(0.5, 65.5, 0.5), Vec3(3.5, 65.5, 9.5))
    assert not occ.segment_blocked(Vec3(0.5, 65.5, 0.5), Vec3(0.5, 65.5, 5.5), ignore=frozenset({(0, 65, 5)}))
    # the start cell never blocks, and a zero-length segment is clear
    assert not VoxelOcclusion([(0, 65, 0)]).segment_blocked(Vec3(0.5, 65.5, 0.5), Vec3(0.5, 65.5, 3.5))
    assert not occ.segment_blocked(Vec3(0.5, 65.5, 0.5), Vec3(0.5, 65.5, 0.5))
    # negative directions
    assert VoxelOcclusion([(-3, 64, -3)]).segment_blocked(Vec3(0.2, 64.5, 0.2), Vec3(-5.5, 64.5, -5.5))


def test_occlusion_sets_visible_fraction_and_filters():
    wall = [(x, y, 5) for x in range(-3, 4) for y in range(60, 70)]
    occ = VoxelOcclusion(wall)
    st = _state(entities=[_blaze("hidden", 0.0, 64.0, 10.0)])
    pf = LabelProjector(CAM).project_frame(st, frame_id=0, occlusion=occ)
    assert pf.labels == () and pf.dropped == {"occluded": 1} and pf.labelled  # fully hidden: never a box, frame still complete
    strict = LabelProjector(CAM, settings=ProjectionSettings(min_visible_fraction=0.2))
    assert strict.project(st, frame_id=0, occlusion=occ) == []
    (open_lab,) = LabelProjector(CAM, settings=GEOM).project(st, frame_id=0, occlusion=VoxelOcclusion([]))
    assert open_lab.visible_fraction == 1.0
    half = VoxelOcclusion([(x, 64, 5) for x in range(-3, 4)])  # a low wall hides the lower half
    (half_lab,) = LabelProjector(CAM, settings=GEOM).project(st, frame_id=0, occlusion=half)
    assert 0.0 < half_lab.visible_fraction < 1.0


def test_distance_filter_and_sorting():
    st = _state(entities=[_blaze("far", 0.0, 64.0, 60.0), _blaze("near", 1.0, 64.0, 6.0)])
    labels = LabelProjector(CAM, settings=GEOM).project(st, frame_id=0)
    assert [lb.entity_ref for lb in labels] == ["near", "far"]
    capped = LabelProjector(CAM, settings=ProjectionSettings(max_distance=30.0, require_visibility=False)).project(st, frame_id=0)
    assert [lb.entity_ref for lb in capped] == ["near"]


def test_los_filter_keeps_only_visible_entities():
    wall = VoxelOcclusion([(x, y, 5) for x in range(-1, 2) for y in range(60, 70)])
    st = _state(
        entities=[_blaze("behind_wall", 0.0, 64.0, 10.0), _blaze("visible", 6.0, 64.0, 12.0), _blaze("behind_me", 0.0, 64.0, -8.0), _blaze("far", 20.0, 64.0, 90.0)],
        blocks=[
            TeacherBlock(pos=(0, 60, 10), block_id="minecraft:lava"),  # in view but behind the wall
            TeacherBlock(pos=(6, 60, 12), block_id="minecraft:lava"),
            TeacherBlock(pos=(0, 60, -10), block_id="minecraft:lava"),  # behind the camera
        ],
    )
    out = los_filter(st, CAM, occlusion=wall, max_distance=64.0)
    assert out.los_filtered and out.provenance is Provenance.PRIVILEGED
    assert [e.ref for e in out.entities] == ["visible"]
    assert [b.pos for b in out.blocks] == [(6, 60, 12)]
    blind = los_filter(TeacherState(provenance=Provenance.SIM, entities=st.entities), CAM)
    assert blind.entities == () and blind.los_filtered


def test_projection_agrees_with_runtime_camera_model():
    """Labels use exactly the runtime projection (no second camera model)."""
    st = _state(entities=[_blaze("a", 2.0, 63.0, 14.0)], facing=(15.0, 8.0))
    (lab,) = LabelProjector(CAM, settings=GEOM).project(st, frame_id=0)
    box = AABB(Vec3(1.7, 63.0, 13.7), Vec3(2.3, 64.8, 14.3))
    expected, _ = CAM.project_aabb(Vec3(*EYE), st.facing_obj(), box)
    assert lab.bbox_px == pytest.approx(expected)


def test_unknown_visibility_is_dropped_by_default():
    behind_wall = _state(entities=[_blaze("hidden", 0.0, 64.0, 10.0)])
    pf = LabelProjector(CAM).project_frame(behind_wall, frame_id=0)  # no occlusion data at all
    assert pf.labels == () and not pf.labelled and pf.reason == "visibility_unknown"
    wall = VoxelOcclusion([(x, y, 5) for x in range(-3, 4) for y in range(60, 70)])
    assert LabelProjector(CAM).project(behind_wall, frame_id=0, occlusion=wall) == []
    (seen,) = LabelProjector(CAM).project(behind_wall, frame_id=0, occlusion=VoxelOcclusion([]))
    assert seen.visible_fraction == 1.0 and LOS_CHECKED_TAG not in seen.tags
    # a line-of-sight-checked state keeps labels of unknown visibility, tagged
    los = TeacherState(provenance=Provenance.STATE_LOS, eye=EYE, facing=(0.0, 0.0), entities=behind_wall.entities)
    (tagged,) = LabelProjector(CAM).project(los, frame_id=0)
    assert tagged.visible_fraction is None and LOS_CHECKED_TAG in tagged.tags
    checked = los_filter(behind_wall, CAM, occlusion=VoxelOcclusion([]))
    assert checked.los_filtered and LOS_CHECKED_TAG in LabelProjector(CAM).project(checked, frame_id=0)[0].tags
    frustum_only = los_filter(behind_wall, CAM)
    assert not frustum_only.los_filtered and LabelProjector(CAM).project(frustum_only, frame_id=0) == []


def test_obsidian_counts_only_as_a_portal_frame():
    frame = [(0, y, z) for y in range(64, 69) for z in (0, 3)] + [(0, y, z) for y in (64, 68) for z in (1, 2)]
    lone = [(10, 64, 10), (11, 64, 10)]  # a 2-block obsidian slab on the floor
    blocks = [TeacherBlock(pos=c, block_id="minecraft:obsidian") for c in frame + lone]
    cells = obsidian_frame_cells(blocks)
    assert set(frame) <= cells and not (set(lone) & cells)
    near_portal = [TeacherBlock(pos=(20, 64, 0), block_id="minecraft:crying_obsidian"), TeacherBlock(pos=(20, 65, 0), block_id="minecraft:nether_portal")]
    assert obsidian_frame_cells(near_portal) == frozenset({(20, 64, 0)})
    classes = LabelClassPolicy().classify_blocks(blocks)
    assert set(classes) == {"structure.portal_frame"} and len(classes["structure.portal_frame"]) == len(frame)


def test_dragon_frames_are_not_complete_without_part_boxes():
    dragon = TeacherEntity(ref="d", type_id="minecraft:ender_dragon", pos=(0.0, 70.0, 20.0), aabb=(-4, 70, 16, 4, 78, 24))
    pf = LabelProjector(CAM).project_frame(_state(entities=[dragon]), frame_id=0, occlusion=VoxelOcclusion([]))
    assert [lb.cls for lb in pf.labels] == ["entity.minecraft.ender_dragon"]
    assert not pf.labelled and pf.reason == "dragon_parts_unknown"


def test_per_frame_camera_override():
    st = _state(entities=[_blaze("a", 2.0, 64.0, 10.0)])
    wide = LabelProjector(CAM, settings=GEOM).project(st, frame_id=0)[0]
    narrow = LabelProjector(CAM, settings=GEOM).project(st, frame_id=0, camera=CameraModel(W, H, 30.0))[0]
    assert narrow.vfov_deg == 30.0 and (narrow.bbox_px[2] - narrow.bbox_px[0]) > (wide.bbox_px[2] - wide.bbox_px[0])
