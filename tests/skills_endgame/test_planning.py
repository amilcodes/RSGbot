"""Pure planning helpers of the set pieces: eye crafting, throw records, the sinking check,
crystal bookkeeping and station choice, pillar matching, the climb bridge, room records and
the frame ring."""

import math

import pytest

from rsg.core.ledger import CoordEntry, CoordKind, EntryStatus
from rsg.core.observation import Detection
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Dimension, Vec3
from rsg.motor.geometry import Heading
from rsg.skills.endgame.crystals import CrystalBook, CrystalSighting, bridge_plan, match_pillar, next_station, pick_tower
from rsg.skills.endgame.eyes import ThrowRecord, plan_eye_craft, record_from_entry
from rsg.skills.endgame.geometry import bearing_to
from rsg.skills.endgame.portal_room import FrameRing
from rsg.skills.endgame.stronghold import ExitRec, Room, ScanResult, cardinal, doorway_offset
from rsg.skills.endgame.geometry import ScanRay
from rsg.skills.endgame.triangulate import sank_near

EYE, PEARL, ROD, POWDER = "minecraft:ender_eye", "minecraft:ender_pearl", "minecraft:blaze_rod", "minecraft:blaze_powder"
CENTRES = [(42.0, 0.0), (33.0, 24.0), (12.0, 39.0), (-13.0, 39.0), (-34.0, 24.0), (-42.0, -1.0), (-34.0, -25.0), (-13.0, -40.0), (12.0, -40.0), (33.0, -25.0)]


# --- eyes ----------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "counts,target,expect",
    [
        ({PEARL: 14, ROD: 7}, 14, (7, 14, 0)),  # 7 rods -> 14 powder -> 14 eyes
        ({PEARL: 16, ROD: 8}, 16, (8, 16, 0)),
        ({PEARL: 14, ROD: 7, EYE: 4}, 14, (5, 10, 0)),  # only what is missing
        ({PEARL: 14, POWDER: 3, ROD: 6}, 14, (6, 14, 0)),  # powder first: 11 more need 6 rods
        ({PEARL: 9, ROD: 7}, 14, (5, 9, 5)),  # pearls short
        ({PEARL: 20, ROD: 3}, 14, (3, 6, 8)),  # rods short
        ({EYE: 15}, 14, (0, 0, 0)),
        ({}, 14, (0, 0, 14)),
    ],
)
def test_plan_eye_craft(counts, target, expect):
    assert plan_eye_craft(counts, target, 2) == expect


def test_throw_record_observation():
    r = ThrowRecord(1, 10.0, 70.0, -5.0, 33.5, 0.4, 0.1, "rising", "dropped", True)
    o = r.observation()
    assert o is not None and o.yaw == 33.5 and o.behaviour == "rising" and o.sigma_deg == pytest.approx(0.4)
    assert ThrowRecord(2, 0, 0, 0, None, 0.4, None, "sinking", "dropped", True).observation() is None
    d = r.as_dict()
    assert d["position"] == (10.0, 70.0, -5.0) and d["fov_verified"] is True


def entry(kind, pos, attrs, *, tick=1, status=EntryStatus.PROPOSED):
    return CoordEntry(entry_id=f"e{tick}", kind=kind, dimension=Dimension.OVERWORLD, pos=Vec3(*pos), confidence=0.9, provenance=Provenance.PIXEL_OVERLAY, stamp=Stamp(tick=tick, wall=float(tick)), status=status, proposer="t", attrs=attrs)


def test_record_from_entry():
    e = entry(CoordKind.EYE_THROW, (1.0, 64.0, 2.0), {"yaw": 12.5, "sigma_deg": 0.3, "behaviour": "rising", "outcome": "shattered", "throw_id": 4})
    r = record_from_entry(e)
    assert r is not None and r.yaw == 12.5 and r.outcome == "shattered" and r.entry_id == "e1"
    # a behaviour-only throw (never aligned) is kept for the sinking check
    r2 = record_from_entry(entry(CoordKind.EYE_THROW, (0, 64, 0), {"yaw": None, "behaviour": "sinking"}))
    assert r2 is not None and r2.yaw is None
    assert record_from_entry(entry(CoordKind.EYE_THROW, (0, 64, 0), {"behaviour": "unknown"})) is None


def test_sank_near_needs_a_sinking_throw_within_the_sink_distance():
    target = (136.0, -88.0)
    far = ThrowRecord(1, 100.0, 70, -88.0, 90.0, 0.3, None, "sinking", "dropped", True)
    near_rising = ThrowRecord(2, 130.0, 70, -88.0, 90.0, 0.3, None, "rising", "dropped", True)
    near_sinking = ThrowRecord(3, 130.0, 70, -85.0, 90.0, 0.3, None, "sinking", "dropped", True)
    assert sank_near([far, near_rising], target, 12.0) is None
    assert sank_near([far, near_rising, near_sinking], target, 12.0) is near_sinking


# --- crystals --------------------------------------------------------------------------------------------------------------


def det():
    return Detection(cls="entity.minecraft.end_crystal", confidence=0.9)


def sighting_to(eye, pillar, *, est=None, caged=False):
    cx, cz = CENTRES[pillar]
    b = bearing_to(eye.x, eye.z, cx + 0.5, cz + 0.5)
    return CrystalSighting(b, 20.0, est, caged, det())


def test_match_pillar_by_bearing_and_distance():
    eye = Vec3(-30.0, 62.0, 2.0)
    for i in (0, 1, 9):
        m = match_pillar(eye, sighting_to(eye, i), CENTRES)
        assert m is not None and m[0] == i
        assert m[1] == pytest.approx(math.hypot(CENTRES[i][0] + 0.5 - eye.x, CENTRES[i][1] + 0.5 - eye.z), abs=0.6)
    # a bearing between pillars matches nothing
    assert match_pillar(eye, CrystalSighting(bearing_to(eye.x, eye.z, 40.0, 12.0), 15.0, None, False, det()), CENTRES) is None
    # two pillars on (nearly) one bearing: the distance estimate decides
    eye2 = Vec3(0.5, 62.0, 0.5)
    sg = CrystalSighting(bearing_to(eye2.x, eye2.z, 42.5, 0.5), 20.0, 44.0 / math.cos(math.radians(20.0)), False, det())
    assert match_pillar(eye2, sg, CENTRES + [(21.0, 0.0)])[0] == 0
    sg_near = CrystalSighting(sg.bearing, 20.0, 21.0 / math.cos(math.radians(20.0)), False, det())
    assert match_pillar(eye2, sg_near, CENTRES + [(21.0, 0.0)])[0] == 10


def test_crystal_book_and_tower_choice():
    book = CrystalBook(CENTRES)
    assert book.unseen == set(range(10))
    book.see(5, True)
    book.see(1, False)
    book.gone(1)
    book.see(8, True)
    assert book.standing == {5, 8} and book.caged == {5, 8} and 1 in book.destroyed
    here = Vec3(-30.0, 60.0, 0.0)
    assert pick_tower(book, here) == 5  # nearest of caged-standing and never seen
    book.gone(5)
    for i in (0, 2, 3, 4, 6, 7, 9):
        book.gone(i)
    assert pick_tower(book, here) == 8
    book.gone(8)
    assert pick_tower(book, here) is None
    assert pick_tower(book, here, pillar=3) is None  # already destroyed
    # a pillar never seen is climbed only with the hidden-tower opt-in (explicitly or not)
    assert pick_tower(CrystalBook(CENTRES), here, pillar=3) is None
    assert pick_tower(CrystalBook(CENTRES), here) is None
    assert pick_tower(CrystalBook(CENTRES), here, pillar=3, include_unseen=True) == 3
    assert pick_tower(CrystalBook(CENTRES), here, include_unseen=True) == 5  # nearest never seen
    assert book.pillar_of(41.0, 1.0) == 0
    # seen only from a climb and missed from there: another climb, only with the opt-in
    b2 = CrystalBook(CENTRES)
    for i in range(10):
        b2.see(i, False)
    b2.climb_only.add(2)
    assert pick_tower(b2, here) is None and pick_tower(b2, here, include_unseen=True) == 2
    # a sighting on a pillar recorded destroyed revives it; cleared needs all ten destroyed
    b3 = CrystalBook(CENTRES)
    for i in range(10):
        b3.gone(i)
    assert b3.cleared
    b3.revive(4, False)
    assert not b3.cleared and 4 in b3.standing and 4 not in b3.destroyed


def test_next_station_is_across_from_a_pending_pillar():
    book = CrystalBook(CENTRES)
    for i in range(10):
        if i != 0:
            book.gone(i)
    a = next_station(book, 0.0, [], (0.0, 0.0))
    # across the island from pillar 0, half a pillar spacing round (between the opposite pair)
    assert a is not None and abs(abs(a) - 162.0) < 1.0
    assert next_station(book, 0.0, [a], (0.0, 0.0)) is None  # that station was used
    book.see(0, True)  # caged: not for the ground stations
    assert next_station(book, 0.0, [], (0.0, 0.0)) is None


def test_bridge_plan():
    d, n = bridge_plan(True, Heading.WEST, 3.5, 11.0, 6)
    assert d is Heading.EAST and n == math.ceil(11.0 - 3.5) + 1
    # a caged top's bridge also keeps the stand-off from the window
    assert bridge_plan(True, Heading.WEST, 10.0, 11.0, 2, standoff=3.0)[1] == 4
    # an explicit side for an open top (the ring check picks it)
    assert bridge_plan(False, Heading.WEST, 6.0, 11.0, 6, side=Heading.WEST.left)[0] is Heading.WEST.left
    d2, n2 = bridge_plan(False, Heading.WEST, 6.0, 11.0, 6)
    assert d2 is Heading.WEST.right and math.hypot(6.0, n2) >= 11.0
    assert bridge_plan(False, Heading.NORTH, 12.0, 11.0, 6)[1] == 6  # already safe: the dodge length
    # sideways bridges leave the water side free (the way down)
    assert bridge_plan(False, Heading.WEST, 6.0, 11.0, 6, water_side=Heading.WEST.right)[0] is Heading.WEST.left
    assert bridge_plan(False, Heading.WEST, 6.0, 11.0, 6, water_side=Heading.WEST.left)[0] is Heading.WEST.right


# --- rooms and frames -------------------------------------------------------------------------------------------------------


def test_exit_records_round_trip():
    e = ExitRec(90.0, 4.25, "explored", 3, -1.0)
    assert ExitRec.from_list(e.as_list()) == e
    assert ExitRec.from_list([0.0, 2.0, "open", None]).lateral == 0.0
    room = Room(2, Vec3(1.0, 30.0, 2.0), 1, 3, [e, ExitRec(0.0, 3.0)], kind="five_way", entry_yaw=180.0)
    a = room.attrs()
    assert a["stronghold_room"] == 2 and a["parent"] == 1 and a["kind"] == "five_way" and len(a["exits"]) == 2
    assert room.five_way and [x.yaw for x in room.open_exits()] == [0.0]


def test_cardinal_and_doorway_offset():
    assert cardinal(44.0) == 0.0 and cardinal(46.0) == 90.0 and abs(cardinal(-179.0)) == 180.0
    # a doorway centred 1 block to the right of the south axis, wall 4 blocks away
    rays = []
    for k in range(-40, 41, 2):
        yaw = float(k)
        lateral = -4.0 * math.tan(math.radians(yaw))  # + = right of the axis
        rays.append(ScanRay(yaw, 12.0 if 0.0 <= lateral <= 2.0 else 4.0 / math.cos(math.radians(yaw))))
    scan = ScanResult(rays, [], (0.0, 0.0), [], [], [], False, False)
    assert doorway_offset(scan, 0.0, 4.0) == pytest.approx(1.0, abs=0.35)
    assert doorway_offset(None, 0.0, 4.0) == 0.0


def test_frame_ring_bookkeeping():
    ring = FrameRing((10, -4), 30)
    ring.states = {c: None for c in ring.cells}
    first = ring.cells[0]
    ring.states[first] = True
    ring.states[ring.cells[1]] = False
    assert ring.filled == 1 and ring.empty == [ring.cells[1]] and len(ring.unknown) == 10
    assert ring.side_of(BlockPos(12, 30, -4)) == (1, 0) and ring.side_of(BlockPos(9, 30, -6)) == (0, -1)
    assert ring.side_spot((1, 0)) == (13, -4)
    assert (11, -4) in ring.forbidden and (13, -4) not in ring.forbidden  # the interior and frames, not the platform
    assert ring.bounds == (7, -7, 13, -1)


# --- review fixes: exclusions, backtrack target, pie tie-break, climb ceiling, crystal count ------------------


def _fake_run(**over):
    """A stand-in run for the pure helpers (config, facts, memory, view); no body."""
    from types import SimpleNamespace

    from rsg.core.testing import make_view
    from rsg.knowledge.facts import load_fact_base
    from rsg.skills.endgame import EndgameConfig, EndgameFacts
    from rsg.skills.endgame.memory import EndgameMemory

    mem = over.pop("memory", None) or EndgameMemory()
    run = SimpleNamespace(
        ctx=SimpleNamespace(extras={"endgame_memory": mem}, bus=None, facts=None),
        ecfg=over.pop("ecfg", None) or EndgameConfig(),
        efacts=EndgameFacts(load_fact_base()),
        view=over.pop("view", None) or make_view(),
        notes=[],
    )
    run.note = run.notes.append
    for k, v in over.items():
        setattr(run, k, v)
    return run


def test_excluded_chunks_leave_the_posterior():
    from rsg.calculators.triangulation import BayesianSolver, ThrowObservation
    from rsg.knowledge.facts import load_fact_base
    from rsg.skills.endgame.triangulate import drop_excluded

    target = (1000.0 + 8.0, 300.0 + 8.0)  # an eye target (chunk-relative 8, 8)
    throws = [ThrowObservation(x=x, z=z, yaw=bearing_to(x, z, *target), sigma_deg=0.3, behaviour="unknown") for x, z in ((300.0, -400.0), (600.0, -650.0))]
    post = BayesianSolver(load_fact_base(), sigma_deg=0.3).posterior(throws, top_k=20)
    best = post.candidates[0]
    assert drop_excluded(post, set()) is post
    moved = drop_excluded(post, {best.chunk})
    assert moved is not None and moved.candidates[0].chunk != best.chunk
    assert all(c.chunk != best.chunk for c in moved.candidates)
    assert sum(c.probability for c in moved.candidates) == pytest.approx(sum(c.probability for c in post.candidates if c.chunk != best.chunk) / (1.0 - best.probability))
    assert drop_excluded(post, {c.chunk for c in post.candidates}) is None


def test_stale_sinking_throws_never_confirm_a_redig():
    from rsg.skills.endgame.triangulate import throw_key

    old = ThrowRecord(1, 130.0, 70, -85.0, 90.0, 0.3, None, "sinking", "dropped", True)
    fresh = ThrowRecord(2, 131.0, 70, -86.0, 91.0, 0.3, None, "sinking", "dropped", True)
    target = (136.0, -88.0)
    assert sank_near([old], target, 12.0, stale={throw_key(old)}) is None
    assert sank_near([old, fresh], target, 12.0, stale={throw_key(old)}) is fresh


def _room(rid, parent, depth, kind="room", open_exits=1):
    return Room(rid, Vec3(float(rid) * 12.0, 30.0, 0.0), parent, depth, [ExitRec(0.0, 4.0, "open") for _ in range(open_exits)], kind=kind)


def test_backtrack_goes_to_the_last_five_way_never_one_room_up():
    from rsg.skills.endgame.stronghold import backtrack_target

    # root (0) - five-way (1) - rooms 2..11: the deadline fired at depth 11
    rooms = [_room(0, None, 0, open_exits=0), _room(1, 0, 1, kind="five_way")] + [_room(i, i - 1, i) for i in range(2, 12)]
    ancestors = list(reversed(rooms[:11]))  # room 11's ancestors, nearest first
    t = backtrack_target(ancestors, 10)
    assert t is not None and t.room_id == 1 and t.five_way  # not room 10, whose exit leads back to depth 11
    # a five-way at the limit offers nothing within it; then the root (if it has an exit)
    deep = [_room(0, None, 0), _room(1, 0, 10, kind="five_way")]
    assert backtrack_target(list(reversed(deep)), 10).room_id == 0
    assert backtrack_target([_room(5, 4, 5)], 10) is None


async def test_pie_chart_only_breaks_ties_between_top_scores(monkeypatch):
    from rsg.skills.endgame import EndgameConfig
    from rsg.skills.endgame import stronghold as sh

    run = _fake_run(ecfg=EndgameConfig(use_pie_chart=True))
    search = sh.StrongholdSearch(run)
    room = Room(0, Vec3(0.0, 30.0, 0.0), None, 0, [ExitRec(0.0, 4.0, reach=10.0), ExitRec(90.0, 4.0, reach=10.0), ExitRec(180.0, 4.0, reach=2.0)])
    pies = {0.0: 0.1, 90.0: 0.3, 180.0: 0.9}
    asked: list[float] = []

    async def pie(r, yaw):
        asked.append(yaw)
        return pies[yaw]

    monkeypatch.setattr(sh, "pie_spawner", pie)
    order = await search._order(room, None)
    # 0 and 90 tie on score: the pie orders them; 180 (lower score) stays last whatever its pie
    assert [e.yaw for e in order] == [90.0, 0.0, 180.0]
    assert sorted(asked) == [0.0, 90.0]
    assert await search._order(room, None, max_depth=0) == []  # children would exceed the limit


def test_climb_ceiling_is_the_caged_tops_unless_opted_in():
    from rsg.skills.endgame import EndgameConfig
    from rsg.skills.endgame.crystals import climb_ceiling

    run = _fake_run()
    assert climb_ceiling(run) == max(run.efacts.caged_tops) + 1 + run.ecfg.climb_top_margin_blocks
    opt = _fake_run(ecfg=EndgameConfig(climb_hidden_towers=True))
    assert climb_ceiling(opt) == run.efacts.pillar_top_max + 1 + opt.ecfg.climb_top_margin_blocks


def test_crystal_count_is_verified_only_on_positive_evidence():
    from types import SimpleNamespace

    from rsg.core.testing import make_view
    from rsg.gates import signals as S
    from rsg.gates.testing import reading
    from rsg.skills.endgame.dragon import crystals_cleared_verified
    from rsg.skills.endgame.memory import EndgameMemory

    none_seen = SimpleNamespace(detections_of=lambda cls: [])
    one_seen = SimpleNamespace(detections_of=lambda cls: [det()])
    # an unrecorded End visit (pillars never seen) is unknown, never zero
    assert crystals_cleared_verified(_fake_run(), none_seen)[0] is False
    nine = EndgameMemory(crystals={i: ("destroyed", False) for i in range(9)})
    assert crystals_cleared_verified(_fake_run(memory=nine), none_seen)[0] is False
    ten = EndgameMemory(crystals={i: ("destroyed", False) for i in range(10)})
    assert crystals_cleared_verified(_fake_run(memory=ten), none_seen)[0] is True
    assert crystals_cleared_verified(_fake_run(memory=ten), one_seen)[0] is False  # one in view vetoes
    standing = EndgameMemory(crystals={**{i: ("destroyed", False) for i in range(10)}, 3: ("standing", True)})
    assert crystals_cleared_verified(_fake_run(memory=standing), none_seen)[0] is False
    zero = make_view(extras={S.EXTRA_CRYSTALS_ALIVE: reading(0)})
    assert crystals_cleared_verified(_fake_run(view=zero), none_seen)[0] is True


def test_crystal_point_and_the_direction_from_elsewhere():
    from rsg.skills.endgame.crystals import crystal_point, direction_to

    eye = Vec3(-30.0, 62.0, 2.0)
    sg = sighting_to(eye, 1)
    m = match_pillar(eye, sg, CENTRES)
    sg.pillar, sg.horizontal = m
    p = crystal_point(eye, sg, CENTRES)
    assert (p.x, p.z) == (CENTRES[1][0] + 0.5, CENTRES[1][1] + 0.5)
    assert p.y == pytest.approx(eye.y + math.tan(math.radians(sg.elevation)) * sg.horizontal)
    b, e = direction_to(eye, p)
    assert b == pytest.approx(sg.bearing, abs=1.0) and e == pytest.approx(sg.elevation, abs=0.5)
    # after a five-block dodge the same crystal is several degrees off the old bearing
    moved = Vec3(eye.x + 5.0, eye.y, eye.z - 3.0)
    b2, _ = direction_to(moved, p)
    assert abs(((b2 - sg.bearing) + 180.0) % 360.0 - 180.0) > 3.0
    # no range: no point
    assert crystal_point(eye, CrystalSighting(10.0, 5.0, None, False, det()), CENTRES) is None


def test_match_pillar_prefers_pillars_not_recorded_destroyed():
    eye = Vec3(0.5, 62.0, 0.5)
    sg = CrystalSighting(bearing_to(eye.x, eye.z, 42.5, 0.5), 20.0, None, False, det())
    near = CENTRES + [(21.0, 0.0)]
    assert match_pillar(eye, sg, near)[0] == 10  # nearest on the bearing
    assert match_pillar(eye, sg, near, exclude={10})[0] == 0
