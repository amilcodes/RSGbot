"""A lava region that contains an F3-verified lava cell is measured to that cell's surface (live S2
2026-10-07: a pool one block down, 7.5 blocks ahead, read 1.5-1.6 blocks with the raised plane)."""

from __future__ import annotations

import math

from rsg.core.observation import HazardKind
from rsg.core.units import Facing, Vec3
from rsg.perception.detector.camera import CameraModel
from rsg.perception.detector.sources import lava_surface_plane
from rsg.perception.vision.hazards import HazardRegion, region_to_observation
from rsg.perception.vision.hints import META_LAVA_CELLS, ViewHints, hints_from_frame

W, H = 2992, 1800
CAM = CameraModel(W, H, 110.0)
FEET = Vec3(-77.5, 69.0, -5.5)
EYE = 1.62
RAISED = 1.0
NEAR_EDGE = (-78, 68, -13)  # pool cells z -16..-13, one block down


def _pool_region(facing: Facing) -> HazardRegion:
    """The pool's image region: the projected corners of its surface (x -80..-75, z -16..-12)."""
    eye = Vec3(FEET.x, FEET.y + EYE, FEET.z)
    s = 68 + 8 / 9
    pts = [CAM.project_point(eye, facing, Vec3(x, s, z)) for x in (-80, -75) for z in (-16, -12)]
    us, vs = [p[0] for p in pts if p], [p[1] for p in pts if p]
    near_v = max(vs)
    return HazardRegion(kind=HazardKind.LAVA, bbox=(min(us), min(vs), max(us), near_v), nearest_px=(W / 2, near_v), area_px=5e4, confidence=0.9)


def test_region_holding_a_verified_cell_reads_its_true_range() -> None:
    facing = Facing(180.0, 20.0)  # find_lava's sweep pitch: the crosshair lands on stone short of the pool
    r = _pool_region(facing)
    hints = ViewHints(position=FEET, facing=facing, lava_cells=(NEAR_EDGE,))
    plane = lava_surface_plane(r, hints, CAM, EYE, RAISED)
    assert math.isclose(plane, 68 + 8 / 9 - 69.0)
    old = region_to_observation(r, CAM, facing, eye_height=EYE, eye_position=None, plane_above_feet=RAISED).distance_est
    new = region_to_observation(r, CAM, facing, eye_height=EYE, eye_position=None, plane_above_feet=plane).distance_est
    assert old is not None and new is not None
    assert old < 3.0 and 6.0 < new < 8.5


def test_never_nearer_and_only_for_a_matching_lava_region() -> None:
    facing = Facing(180.0, 20.0)
    r = _pool_region(facing)
    up = ViewHints(position=FEET, facing=facing, lava_cells=((-78, 70, -13),))  # lava above the feet: keep the bound
    assert lava_surface_plane(r, up, CAM, EYE, RAISED) == RAISED
    elsewhere = ViewHints(position=FEET, facing=facing, lava_cells=((-60, 68, 10),))  # behind the player
    assert lava_surface_plane(r, elsewhere, CAM, EYE, RAISED) == RAISED
    hints = ViewHints(position=FEET, facing=facing, lava_cells=(NEAR_EDGE,))
    fire = HazardRegion(kind=HazardKind.FIRE, bbox=r.bbox, nearest_px=r.nearest_px, area_px=r.area_px, confidence=0.9)
    assert lava_surface_plane(fire, hints, CAM, EYE, RAISED) == RAISED
    assert lava_surface_plane(r, ViewHints(position=FEET, facing=facing), CAM, EYE, RAISED) == RAISED
    assert lava_surface_plane(r, ViewHints(facing=facing, lava_cells=(NEAR_EDGE,)), CAM, EYE, RAISED) == RAISED  # moving: no position


def test_hint_parsed_from_frame_meta() -> None:
    class F:
        meta = {META_LAVA_CELLS: [(-78, 68, -13), (-77, 68, -14)]}
        gui_scale = None

    assert hints_from_frame(F()).lava_cells == ((-78, 68, -13), (-77, 68, -14))  # type: ignore[arg-type]


def test_cell_just_outside_a_masked_region_still_matches_its_neighbour_surface() -> None:
    """Live P5 05:33: looking down at pitch 46, the visible lava is the pool's near rows (the far row
    with the verified cell sits behind the F3 mask at the top of the frame)."""
    feet = Vec3(-77.5, 69.0, -7.0)
    facing = Facing(180.0, 46.1)
    eye = Vec3(feet.x, feet.y + EYE, feet.z)
    s = 68 + 8 / 9
    near = [CAM.project_point(eye, facing, Vec3(x, s, z)) for x in (-78, -77) for z in (-14, -13)]
    us, vs = [p[0] for p in near if p], [p[1] for p in near if p]
    r = HazardRegion(kind=HazardKind.LAVA, bbox=(min(us), min(vs), max(us), max(vs)), nearest_px=(W / 2, max(vs)), area_px=1e4, confidence=0.9)
    hints = ViewHints(position=feet, facing=facing, lava_cells=((-78, 68, -16),))
    assert math.isclose(lava_surface_plane(r, hints, CAM, EYE, RAISED), 68 + 8 / 9 - 69.0)
    far = ViewHints(position=feet, facing=facing, lava_cells=((-78, 68, -19),))  # three blocks beyond: no match
    assert lava_surface_plane(r, far, CAM, EYE, RAISED) == RAISED
