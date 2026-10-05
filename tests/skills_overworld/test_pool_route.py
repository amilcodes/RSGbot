"""Pure lava-pool bookkeeping, scoop stands and walking routes round keep-out boxes."""

import math

from rsg.core.observation import HazardKind, HazardObservation
from rsg.core.units import BlockPos, Vec3
from rsg.skills.overworld.route import cell_box, inside, route_around, segment_hits_box
from rsg.skills.portal.frame import horizontal_gap
from rsg.skills.portal.pool import LavaPool, lava_cells_from_hazards, scoop_options

POOL = [BlockPos(x, 63, z) for x in range(0, 4) for z in range(0, 3)]


def test_lava_cells_from_hazards_ignores_other_kinds_and_unknown_positions():
    hz = (
        HazardObservation(kind=HazardKind.LAVA, position=Vec3(1.5, 63.9, 2.5), confidence=1.0),
        HazardObservation(kind=HazardKind.LAVA, position=None, confidence=1.0),
        HazardObservation(kind=HazardKind.DROP, position=Vec3(5.5, 64.0, 5.5), confidence=1.0),
    )
    assert lava_cells_from_hazards(hz) == {BlockPos(1, 63, 2)}
    assert lava_cells_from_hazards(None) == set()


def test_pool_bookkeeping():
    p = LavaPool()
    assert p.add(POOL) == 12 and p.add(POOL[:3]) == 0
    p.mark_scooped(POOL[0])
    p.mark_dry(POOL[1])
    assert p.remaining == 10 and POOL[0] not in p.candidates() and POOL[1] not in p.candidates()
    assert p.bbox() == (0, 0, 3, 2) and p.floor_y() == 64
    c = p.center()
    assert c is not None and (c.x, c.z) == (2.0, 1.5)
    assert LavaPool().center() is None and LavaPool().bbox() is None


def test_scoop_options_keep_the_gap_and_the_reach():
    pool = LavaPool(set(POOL))
    opts = scoop_options(pool, feet_y=64, eye_height=1.62, reach=4.3, stand_gap=2.15, here=Vec3(-6, 64, 1))
    assert opts
    covered = {o.cell for o in opts}
    assert covered == set(POOL)  # a 4x3 pool: every cell has some stand (the middle row too)
    for o in opts:
        assert min(horizontal_gap(o.stand, l) for l in POOL) >= 2.15 - 1e-9
        eye = Vec3(o.stand.x, o.stand.y + 1.62, o.stand.z)
        assert eye.distance(pool.surface_point(o.cell)) <= 4.3 + 1e-9
    walks = [o.walk for o in opts]
    assert walks == sorted(walks) or all(abs(a - b) < 0.1 for a, b in zip(walks, sorted(walks)))


def test_scoop_options_respect_blocked_cells_and_extra_lava():
    pool = LavaPool(set(POOL))
    west = {BlockPos(x, 64, z) for x in range(-6, 0) for z in range(-6, 9)}
    opts = scoop_options(pool, feet_y=64, eye_height=1.62, reach=4.3, stand_gap=2.15, here=Vec3(-6, 64, 1), blocked=west)
    assert all(o.stand_cell not in west for o in opts)
    res = BlockPos(1, 63, -4)
    opts2 = scoop_options(pool, feet_y=64, eye_height=1.62, reach=4.3, stand_gap=2.15, here=Vec3(-6, 64, 1), extra_lava=[res])
    assert all(horizontal_gap(o.stand, res) >= 2.15 - 1e-9 for o in opts2)
    pool.scooped |= set(POOL)
    assert scoop_options(pool, feet_y=64, eye_height=1.62, reach=4.3, stand_gap=2.15, here=Vec3(0, 64, 0)) == []


def test_segment_box_hits():
    box = (0.0, 0.0, 4.0, 3.0)
    assert segment_hits_box((-2, 1.5), (6, 1.5), box)
    assert not segment_hits_box((-2, 5), (6, 5), box)
    assert not segment_hits_box((-2, 0), (6, 0), box)  # grazing an edge is outside
    assert inside((1, 1), box) and not inside((0, 1), box)


def test_route_goes_round_the_pool():
    box = cell_box(POOL, 2.2)
    assert box is not None
    here, goal = Vec3(-5, 64, 1.5), Vec3(9, 64, 1.5)
    legs = route_around(here, goal, [box])
    assert legs[-1] == goal and len(legs) >= 2
    pts = [(here.x, here.z)] + [(p.x, p.z) for p in legs]
    for a, b in zip(pts, pts[1:]):
        assert not segment_hits_box(a, b, box)
    straight = math.dist((here.x, here.z), (goal.x, goal.z))
    assert sum(math.dist(a, b) for a, b in zip(pts, pts[1:])) < straight + 12


def test_route_is_straight_when_clear_or_from_inside():
    box = (0.0, 0.0, 4.0, 3.0)
    assert route_around(Vec3(-5, 64, 10), Vec3(9, 64, 10), [box]) == [Vec3(9, 64, 10)]
    assert route_around(Vec3(1, 64, 1), Vec3(9, 64, 1), [box]) == [Vec3(9, 64, 1)]
    assert cell_box([], 1.0) is None
