"""IoU tracker continuity, ego-motion compensation and track lifetime."""

import math

import pytest

from rsg.core.observation import Detection
from rsg.core.units import Facing
from rsg.perception.detector.camera import CameraModel
from rsg.perception.detector.tracker import IoUTracker, ego_shift_px


def det(x: float, y: float, w: float = 30, h: float = 60, cls: str = "entity.minecraft.zombie") -> Detection:
    return Detection(cls=cls, bbox_px=(int(x), int(y), int(x + w), int(y + h)), confidence=0.8)


def ids(ds: list[Detection]) -> list[int | None]:
    return [d.track_id for d in ds]


def test_ids_persist_for_moving_objects() -> None:
    tr = IoUTracker()
    a0, b0 = tr.update([det(100, 100), det(600, 300)], frame_id=0)
    assert a0.track_id != b0.track_id and None not in ids([a0, b0])
    for f in range(1, 30):
        a, b = tr.update([det(100 + 6 * f, 100), det(600 - 4 * f, 300 + 2 * f)], frame_id=f)
        assert a.track_id == a0.track_id and b.track_id == b0.track_id
    assert tr.confirmed(a0.track_id)  # type: ignore[arg-type]


def test_input_order_and_untracked_passthrough() -> None:
    tr = IoUTracker()
    nobox = Detection(cls="structure.bastion", confidence=0.4)
    out = tr.update([det(10, 10), nobox, det(500, 10)], frame_id=0)
    assert out[1] is nobox and out[1].track_id is None
    assert out[0].bbox_px == (10, 10, 40, 70)


def test_classes_never_match_each_other() -> None:
    tr = IoUTracker()
    (z,) = tr.update([det(100, 100)], frame_id=0)
    (s,) = tr.update([det(100, 100, cls="entity.minecraft.skeleton")], frame_id=1)
    assert s.track_id != z.track_id


def test_short_occlusion_keeps_id_long_one_does_not() -> None:
    tr = IoUTracker(max_age=3)
    (a,) = tr.update([det(100, 100)], frame_id=0)
    (a1,) = tr.update([det(105, 100)], frame_id=1)
    for f in range(2, 4):
        tr.update([], frame_id=f)  # occluded for 2 frames, the box coasts with its velocity
    (a2,) = tr.update([det(120, 100)], frame_id=4)
    assert a2.track_id == a.track_id == a1.track_id
    for f in range(5, 10):
        tr.update([], frame_id=f)
    (b,) = tr.update([det(150, 100)], frame_id=10)
    assert b.track_id != a.track_id
    assert all(t.track_id != a.track_id for t in tr.tracks)


def test_two_crossing_objects_keep_identity() -> None:
    tr = IoUTracker()
    a0, b0 = tr.update([det(100, 100), det(400, 160)], frame_id=0)
    for f in range(1, 12):
        a, b = tr.update([det(100 + 15 * f, 100), det(400 - 15 * f, 160)], frame_id=f)
        assert (a.track_id, b.track_id) == (a0.track_id, b0.track_id)


@pytest.mark.parametrize("fov", [70.0, 30.0])
def test_ego_motion_compensation_keeps_ids_during_a_turn(fov: float) -> None:
    cam = CameraModel(1280, 720, fov)
    prev = Facing(0.0, 0.0)
    shifts: list[tuple[float, float]] = []
    with_comp = IoUTracker()
    without = IoUTracker()
    x = 600.0
    (c0,) = with_comp.update([det(x, 300)], frame_id=0)
    (n0,) = without.update([det(x, 300)], frame_id=0)
    lost = False
    for f in range(1, 6):
        cur = Facing(prev.yaw + 6.0, 0.0)  # turning right: static content slides left
        sh = ego_shift_px(cam, prev, cur)
        shifts.append(sh)
        x += sh[0]
        (c,) = with_comp.update([det(x, 300)], frame_id=f, shift=sh)
        (n,) = without.update([det(x, 300)], frame_id=f)
        assert c.track_id == c0.track_id
        lost |= n.track_id != n0.track_id
        prev = cur
    assert all(s[0] < 0 for s in shifts)
    assert shifts[0][0] == pytest.approx(-cam.focal_px * math.tan(math.radians(6.0)))
    assert lost  # at these turn rates a naive IoU tracker loses the box


def test_ego_shift_signs() -> None:
    cam = CameraModel(1280, 720, 70.0)
    assert ego_shift_px(cam, None, Facing(0, 0)) == (0.0, 0.0)
    dx, dy = ego_shift_px(cam, Facing(0, 0), Facing(0, 10))  # looking further down: content moves up
    assert dx == pytest.approx(0.0) and dy < 0
    dx2, _ = ego_shift_px(cam, Facing(179.0, 0), Facing(-179.0, 0))  # wraps through 180
    assert dx2 == pytest.approx(-cam.focal_px * math.tan(math.radians(2.0)))


def test_generic_and_specific_classes_share_a_track() -> None:
    """The classical classifier flips between hitbox.entity and a name as the aspect crosses a band edge."""
    tr = IoUTracker()
    first = None
    for f in range(12):
        cls = "entity.minecraft.enderman" if f % 2 else "hitbox.entity"
        (d,) = tr.update([det(200 + 5 * f, 150, cls=cls)], frame_id=f)
        first = first or d.track_id
        assert d.track_id == first and d.cls == cls  # the detection keeps its own class
    (t,) = tr.tracks
    assert t.cls == "entity.minecraft.enderman"  # the track keeps the most specific class
    (h1,) = tr.update([det(300, 150, w=30, h=20, cls="hitbox.head")], frame_id=20)
    (h2,) = tr.update([det(302, 150, w=30, h=20, cls="hitbox.head.enderman")], frame_id=21)
    assert h1.track_id == h2.track_id


def test_two_different_names_never_share_a_track() -> None:
    tr = IoUTracker()
    (a,) = tr.update([det(100, 100, cls="entity.minecraft.enderman")], frame_id=0)
    (b,) = tr.update([det(101, 100, cls="entity.minecraft.player")], frame_id=1)
    assert a.track_id != b.track_id
