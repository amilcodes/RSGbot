"""SpatialMemory (rsg/worldmodel/spatial.py): grid, trail, sectors, frontier, loops, persistence,
Nether mapping, the ruleset boundary, view feeding and the MAP text size bounds."""

import json
import math

import pytest

from rsg.core.observation import Detection, F3Readout, HazardKind, HazardObservation, HudState, Reading
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Dimension, Facing, Vec3
from rsg.supervisor.testing import sup_view
from rsg.worldmodel import spatial as sp
from rsg.worldmodel.spatial import SpatialConfig, SpatialMemory, approx_tokens


def walk(m, pts, *, t0=0.0, speed=4.0, dim="minecraft:overworld", y=64.0, step=1.0):
    """Walk the polyline ``pts`` at ``speed`` b/s, observing every ``step`` blocks. Returns the end time."""
    t = t0
    x0, z0 = pts[0]
    m.observe_position(t, x0, y, z0, dim)
    for x1, z1 in pts[1:]:
        d = math.hypot(x1 - x0, z1 - z0)
        n = max(1, int(d / step))
        for i in range(1, n + 1):
            t += d / n / speed
            m.observe_position(t, x0 + (x1 - x0) * i / n, y, z0 + (z1 - z0) * i / n, dim, yaw=sp.bearing(x0, z0, x1, z1))
        x0, z0 = x1, z1
    return t


# -- geometry ---------------------------------------------------------------------------------------------------
def test_bearing_and_sectors_follow_the_f3_convention():
    assert sp.bearing(0, 0, 0, 10) == pytest.approx(0.0)  # south (+Z)
    assert sp.bearing(0, 0, -10, 0) == pytest.approx(90.0)  # west (-X)
    assert abs(sp.bearing(0, 0, 0, -10)) == pytest.approx(180.0)  # north
    assert sp.bearing(0, 0, 10, 0) == pytest.approx(-90.0)  # east
    assert [sp.compass(y) for y in (0, 45, 90, 180, -90, -45, 10, -170)] == ["S", "SW", "W", "N", "E", "SE", "S", "N"]
    assert sp.sector_yaw(8) == 180.0 and sp.sector_yaw(12) == -90.0
    dx, dz = sp.direction(90.0)
    assert dx == pytest.approx(-1.0) and abs(dz) < 1e-9


def test_resource_kinds_normalise_every_source():
    rk = sp.resource_kind
    assert rk("minecraft:oak_log") == "tree:oak"
    assert rk("block.minecraft.birch_log") == "tree:birch"
    assert rk("tree_trunk/spruce") == "tree:spruce"
    assert rk("minecraft:iron_ore") == "ore:iron" and rk("ore/coal") == "ore:coal" and rk("minecraft:nether_gold_ore") == "ore:gold"
    assert rk("minecraft:andesite") == "stone" and rk("minecraft:gravel") == "gravel" and rk("minecraft:red_sand") == "sand"
    assert rk("entity.minecraft.piglin") == "mob:piglin" and rk("mob/enderman") == "mob:enderman"
    assert rk("structure.bastion.housing") == "structure:bastion" and rk("structure/village") == "structure:village"
    assert rk("minecraft:warped_stem") == "warped_forest" and rk("minecraft:warped_nylium") == "warped_forest"
    assert rk("minecraft:dirt") is None and rk("entity.minecraft.zombie") is None
    assert sp.hostile("entity.minecraft.zombie") and sp.hostile("mob/creeper") and not sp.hostile("entity.minecraft.cow")
    assert sp.outcome_flag("motor.blocked") == ("blocked", True)
    assert sp.outcome_flag("motor.fell") == ("fell", False)
    assert sp.outcome_flag("nether.travel_blocked") == ("blocked", True)
    assert sp.outcome_flag("overworld.no_tool") is None


# -- grid and trail -----------------------------------------------------------------------------------------------
def test_grid_records_visits_time_and_y_range():
    m = SpatialMemory()
    t = walk(m, [(0.5, 0.5), (20.5, 0.5)], speed=4.0)
    for i in range(10):  # stand still 10 s
        m.observe_position(t + i + 1, 20.5, 66.0, 0.5, "minecraft:overworld")
    g = m.grid("overworld")
    cells = m.visited_cells("overworld")
    assert len(cells) == 6  # x 0..20 in 4-block cells
    c0 = g.cells[(0, 0)]
    assert c0.visits == 1 and c0.y_min == 64.0
    end = g.cells[(5, 0)]
    assert end.time_s >= 9.0 and end.y_max == 66.0
    # walking back re-enters the cells: visits count entries, not samples
    walk(m, [(20.5, 0.5), (0.5, 0.5)], t0=t + 20)
    assert g.cells[(2, 0)].visits == 2


def test_trail_samples_every_two_blocks_and_compresses_standing_still():
    m = SpatialMemory()
    t = walk(m, [(0, 0), (0, 40)], speed=4.0, step=0.5)
    g = m.grid()
    assert 18 <= len(g.trail) <= 22  # ~one sample per 2 blocks
    n = len(g.trail)
    for i in range(30):
        m.observe_position(t + i * 0.5, 0.0, 64.0, 40.0, "minecraft:overworld")
    assert len(g.trail) == n  # standing still adds nothing
    # slow walking: one sample per second at least
    for i in range(1, 6):
        m.observe_position(t + 20 + i, 0.0, 64.0, 40.0 + 0.8 * i, "minecraft:overworld")
    assert len(g.trail) >= n + 4


def test_trail_breaks_at_teleports_deaths_and_thins_old_samples():
    m = SpatialMemory(SpatialConfig(trail_max=200))
    t = walk(m, [(0, 0), (10, 0)])
    m.observe_position(t + 0.5, 200.0, 64.0, 0.0, "minecraft:overworld")  # a jump: new segment
    g = m.grid()
    assert g.breaks and g.trail[g.breaks[-1]][1] == 200.0
    m.on_death(cause="lava")
    assert g.cells[m.cell_of(200, 0)].flag("died") == 1 and m.deaths[-1]["cause"] == "lava"
    m.observe_position(t + 30, 0.0, 64.0, 0.0, "minecraft:overworld")
    assert len(g.breaks) == 2
    walk(m, [(0, 0), (0, 500)], t0=t + 31)
    assert len(g.trail) <= 200 and g.breaks  # thinned, segment starts kept


def test_a_fall_marks_the_edge_as_a_drop():
    m = SpatialMemory()
    m.observe_position(0.0, 0.5, 70.0, 0.5, "minecraft:overworld")
    m.observe_position(0.5, 2.5, 62.0, 0.5, "minecraft:overworld")
    assert m.grid().cells[(0, 0)].flag("drop") == 1
    assert m.grid().cells[(0, 0)].flag("fell") == 1 or m.grid().cells[m.cell_of(2.5, 0.5)].flag("fell") == 1


# -- derived views ---------------------------------------------------------------------------------------------
def test_sector_extent_and_frontier_prefer_unexplored_unblocked_bearings():
    m = SpatialMemory()
    t = walk(m, [(0, 0), (0, 40), (0, 0), (40, 0), (0, 0)])  # south and east explored
    ext = m.sector_extent()
    assert ext[sp.sector_of(0)] >= 36 and ext[sp.sector_of(-90)] >= 36 and ext[sp.sector_of(180)] == 0
    fs = m.frontier(0.0, 0.0)
    assert fs[0].blocked is None
    assert fs[0].name not in ("S", "SSE", "SE", "ESE", "E", "SSW", "ENE") and fs[0].explored < 0.2  # away from the explored arms
    south = next(f for f in fs if f.name == "S")
    assert south.explored > 0.3 and fs[0].explored < south.explored
    # lava 6 blocks north-west makes that bearing unsafe
    m.mark("overworld", -4.0, -4.0, "lava", t=t)
    fs2 = m.frontier(0.0, 0.0)
    nw = next(f for f in fs2 if f.name == "NW")
    assert nw.blocked is not None and "lava" in nw.blocked
    assert all(f.blocked is None for f in fs2[:3])
    assert m.best_cardinal(0.0, 0.0) in (90.0, 180.0)


def test_dead_ends_from_outcomes_and_failures():
    m = SpatialMemory()
    walk(m, [(0, 0), (0, 10)])  # facing south at (0, 10)
    assert m.on_outcome("motor.blocked") == "blocked"
    assert m.on_outcome("motor.blocked") == "blocked"
    ahead = m.cell_of(0, 14)
    assert m.grid().cells[ahead].flag("blocked") == 2
    assert m.is_dead_end(0.5, 14.5) == "blocked x2"
    de = m.dead_ends()
    assert de and de[0][2] == "blocked x2" and de[0][3] < 8
    m.note_failure("walk_to:blocked", x=40, z=40)
    m.note_failure("walk_to:timeout", x=40, z=40)
    assert m.is_dead_end(40, 40) == "failed x2"
    fs = m.frontier(0.0, 10.0)
    assert next(f for f in fs if f.name == "S").blocked  # the blocked cell is right ahead


def test_oscillation_is_detected_and_a_straight_walk_is_not():
    m = SpatialMemory()
    t = walk(m, [(0, 0), (60, 0)], speed=4.0)  # 15 s straight
    assert m.check_loop() is None
    pts = [(60, 0), (66, 0)] * 8
    t = walk(m, pts, t0=t, speed=2.0)
    w = m.check_loop()
    assert w is not None and w.kind == "oscillating" and w.radius <= 16.0 and w.path >= 20 and 55 <= w.center[0] <= 70
    assert "oscillating" in w.detail
    # cooling down: no second warning while still in the area
    t = walk(m, [(60, 0), (66, 0), (60, 0)], t0=t, speed=2.0)
    assert m.check_loop() is None
    assert m.active_warning() is w
    assert m.revisit_ratio(60.0) > 0.4


def test_stuck_area_needs_no_progress_and_a_small_area():
    m = SpatialMemory()
    ring = [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)]
    t = 0.0
    for _ in range(6):
        t = walk(m, ring, t0=t, speed=1.0)  # 40 blocks per lap, 40 s
    w0 = m.check_loop(since_progress_s=10.0)
    assert w0 is None or w0.kind == "oscillating"  # progress was recent: never "stuck"
    m2 = SpatialMemory(SpatialConfig(loop_max_radius_blocks=4.0))
    t = 0.0
    for _ in range(4):
        t = walk(m2, ring, t0=t, speed=1.0)
    assert m2.check_loop(since_progress_s=30.0) is None  # progress was recent
    w = m2.check_loop(since_progress_s=150.0)
    assert w is not None and w.kind == "stuck_area" and "no progress for 150s" in w.detail


def test_oscillation_is_suppressed_while_progress_is_recent():
    """Harvesting a tree cluster walks back and forth with the inventory growing: not a loop."""
    pts = [(0, 0), (6, 0)] * 8
    m = SpatialMemory()
    walk(m, pts, speed=2.0)
    assert m.check_loop(since_progress_s=10.0) is None
    m2 = SpatialMemory()
    walk(m2, pts, speed=2.0)
    w = m2.check_loop(since_progress_s=45.0)
    assert w is not None and w.kind == "oscillating"


def test_slow_shuffle_under_a_canopy_is_stuck_after_a_minute():
    """The live S1 stall (attempt 20261006-075129): ~30 blocks of shuffling along an 8-block line for
    two minutes with no log. The tuned defaults flag it once a minute has passed without progress."""
    m = SpatialMemory()
    t = 0.0
    m.observe_position(t, -80.0, 64.0, -4.3, "overworld")
    for i in range(70):  # 1 sample / s, ~0.4 b/s back and forth
        t += 1.0
        x = -80.0 + 4.0 * math.sin(i / 6.0)
        m.observe_position(t, x, 64.0, -4.3, "overworld")
    assert m.check_loop(since_progress_s=50.0) is None  # under stuck_after_s
    w = m.check_loop(since_progress_s=70.0)
    assert w is not None and w.kind == "stuck_area" and w.radius <= 6.0


def test_nearest_resources_and_route_back():
    m = SpatialMemory()
    t = walk(m, [(0, 0), (0, 30), (30, 30), (30, 0), (5, 0), (5, 40), (60, 40)])
    m.sight("overworld", 10.0, 50.0, "ore:iron", t=t, approx=True, source="spotter")
    m.sight("overworld", 70.0, 45.0, "tree:oak", t=t, approx=False, source="f3_target")
    nr = m.nearest_resources()
    d, yaw, s = nr["ore:iron"]
    assert d == pytest.approx(math.hypot(50, 10), abs=0.5) and s.approx
    assert sp.compass(yaw) in ("W", "WNW", "WSW", "SW")
    # the route back to the start follows the trail, with the loop through (30, *) cut
    wps = m.route_back(0.0, 0.0)
    assert wps[-1] == (0.0, 0.0)
    assert all(math.hypot(a[0] - b[0], a[1] - b[1]) <= 12 for a, b in zip([(60, 40)] + wps, wps))
    assert m.path_length(wps, (60.0, 40.0)) < 160  # the 30-block detour east is cut (full trail ~205)


# -- dimensions / Nether mapping ----------------------------------------------------------------------------------
def test_portal_transit_records_both_ends_and_the_x8_mapping():
    m = SpatialMemory()
    t = walk(m, [(0, 0), (80, -24)])
    m.observe_position(t + 4, 10.5, 70.0, -3.0, "minecraft:the_nether")
    assert m.dim == "the_nether" and m.stats["transits"] == 1
    kinds = {(l.dim, l.kind) for l in m.landmarks}
    assert ("overworld", "portal") in kinds and ("the_nether", "portal") in kinds
    assert sp.overworld_to_nether(80, -24) == (10, -3) and sp.nether_to_overworld(10, -3) == (80, -24)
    assert sp.map_point(80, -24, "minecraft:overworld", "minecraft:the_nether") == (10, -3)
    assert sp.map_point(1, 1, "overworld", "the_end") is None
    walk(m, [(10.5, -3), (40, -3)], t0=t + 5, dim="minecraft:the_nether", y=70)
    text = m.map_text(ascii_map=True)
    assert "portal links" in text and "overworld portal (80, -24) -> here (10, -3)" in text
    assert "routes back: portal" in text
    compact = m.map_text(phase="nether_search")
    assert compact.startswith("@ the_nether") and "near: portal (10, -3)".replace(", ", ",") in compact
    # the overworld map is kept while in the Nether
    assert len(m.visited_cells("overworld")) > 10 and m.grid("overworld").cells


# -- views / ruleset boundary ------------------------------------------------------------------------------------
def _view(tick, **kw):
    base = dict(phase="overworld_kit", position=Vec3(0.5, 64.0, 0.5), dimension=Dimension.OVERWORLD, facing=Facing(0.0, 0.0))
    base.update(kw)
    return sup_view(tick, **base)


def test_views_feed_hazards_detections_f3_and_death():
    m = SpatialMemory()
    f3 = F3Readout(xyz=Vec3(0.5, 64, 0.5), targeted_block=BlockPos(1, 64, 3), targeted_block_id="minecraft:iron_ore", biome="minecraft:plains")
    v = _view(
        100,
        f3=f3,
        hazards=(HazardObservation(kind=HazardKind.LAVA, yaw_offset_deg=0.0, distance_est=10.0, confidence=0.9),),
        detections=(Detection(cls="entity.minecraft.zombie", yaw_offset_deg=90.0, distance_est=8.0, confidence=0.8), Detection(cls="block.minecraft.oak_log", world_yaw=-90.0, distance_est=12.0, confidence=0.9)),
        hud=HudState(health=20.0, underwater=True),
    )
    assert m.observe_view(v)
    assert not m.observe_view(v)  # same seq: deduplicated
    g = m.grid("overworld")
    assert g.cells[m.cell_of(1.5, 3.5)].res["ore:iron"].approx is False
    assert g.cells[m.cell_of(0.5, 10.5)].flag("lava") == 1  # 10 blocks south (facing yaw 0)
    assert g.cells[m.cell_of(-7.5, 0.5)].flag("mob") == 1  # 8 blocks west (yaw 0 + 90)
    assert "tree:oak" in g.cells[m.cell_of(12.5, 0.5)].res  # world yaw -90 = east
    assert g.cells[m.cell_of(0.5, 0.5)].flag("water") == 1 and g.cells[m.cell_of(0.5, 0.5)].biome == "plains"
    from rsg.core.observation import DeathInfo

    m.observe_view(_view(140, seq=2, death=DeathInfo(dead=True)))
    assert g.cells[m.cell_of(0.5, 0.5)].flag("died") == 1 and len(m.deaths) == 1
    m.observe_view(_view(160, seq=3, death=DeathInfo(dead=True)))
    assert len(m.deaths) == 1  # one death, one record


def test_privileged_readings_never_feed_the_map():
    m = SpatialMemory()
    pos = Reading.ok(Vec3(100.0, 64.0, 100.0), provenance=Provenance.PRIVILEGED, stamp=Stamp(tick=10, wall=1.0), source="oracle")

    class V:
        seq = 7
        clock = type("C", (), {"igt_ticks": 200})()
        position = pos
        dimension = Reading.ok(Dimension.OVERWORLD, provenance=Provenance.PRIVILEGED, stamp=Stamp(tick=10, wall=1.0), source="oracle")
        facing = None

    assert m.observe_view(V()) is False
    assert m.pos is None and not m.dims and m.stats["refused"] == 1
    # CoordinateBook entries with a privileged provenance are not mirrored either
    from rsg.core.ledger import CoordEntry, CoordKind

    e1 = CoordEntry(entry_id="c1", kind=CoordKind.OW_PORTAL, dimension=Dimension.OVERWORLD, pos=Vec3(5, 64, 5), confidence=0.9, provenance=Provenance.PIXEL_OVERLAY, stamp=Stamp(tick=1, wall=0.0), proposer="wm")
    e2 = CoordEntry(entry_id="c2", kind=CoordKind.BED_SPAWN, dimension=Dimension.OVERWORLD, pos=Vec3(9, 64, 9), confidence=0.9, provenance=Provenance.PRIVILEGED, stamp=Stamp(tick=1, wall=0.0), proposer="oracle")
    assert m.sync_landmarks([e1, e2]) == 1
    assert [l.ref for l in m.landmarks] == ["c1"]


def test_spotter_results_become_approximate_cells_once():
    from rsg.vision_advisor.types import SpotResult, SpotStatus, SpotTarget, TargetClass

    m = SpatialMemory()
    m.observe_position(1.0, 0.5, 64.0, 0.5, "minecraft:overworld", yaw=0.0)
    res = SpotResult(SpotStatus.OK, targets=(SpotTarget(TargetClass.ORE, 0, 10, 10, 0.8, subtype="iron", distance_blocks=20.0, world=Facing(180.0, 0.0)), SpotTarget(TargetClass.PIT, 0, 5, 5, 0.7, distance_blocks=6.0, world=Facing(90.0, 0.0))))

    class Spotter:
        last = res

    assert m.observe_spotter(Spotter()) == 2
    assert m.observe_spotter(Spotter()) == 0  # the same answer is not counted again
    s = m.grid().cells[m.cell_of(0.5, -19.5)].res["ore:iron"]
    assert s.approx and s.source == "spotter"
    assert m.grid().cells[m.cell_of(-5.5, 0.5)].flag("drop") == 1

    class ListSpotter:
        def latest_targets(self):
            return [{"label": "tree_trunk/birch (look yaw -90, pitch 2)", "distance": 9.0, "confidence": 0.8}]

    assert m.observe_spotter(ListSpotter()) == 1
    assert "tree:birch" in m.grid().cells[m.cell_of(9.5, 0.5)].res


# -- persistence --------------------------------------------------------------------------------------------------
def test_save_reload_round_trip_and_png(tmp_path):
    m = SpatialMemory()
    t = walk(m, [(0, 0), (0, 30), (20, 30)])
    m.sight("overworld", 5, 5, "stone", t=t, approx=False, source="f3_target")
    m.on_outcome("motor.blocked")
    m.observe_position(t + 2, 3.0, 70.0, 4.0, "minecraft:the_nether")
    jp, pp = m.save(tmp_path)
    assert jp.name == "spatial.json" and json.loads(jp.read_text())["version"] == sp.SCHEMA_VERSION
    assert pp is not None and pp.exists() and pp.stat().st_size > 100
    m2 = SpatialMemory.load(jp)
    assert m2.to_json()["dims"] == m.to_json()["dims"]
    assert m2.dim == "the_nether" and m2.pos == pytest.approx(m.pos)
    assert [l.to_json() for l in m2.landmarks] == [l.to_json() for l in m.landmarks]
    # a reloaded map starts a new segment (no transit, no time credited across the gap)
    n_trans = m2.stats["transits"]
    m2.observe_position(t + 500, 50.0, 70.0, 50.0, "minecraft:the_nether")
    assert m2.stats["transits"] == n_trans and m2.grid().breaks
    # the CLI renders it
    assert sp.main([str(tmp_path), "--png", str(tmp_path / "out.png"), "--cells", "21"]) == 0
    assert (tmp_path / "out.png").exists()


# -- the MAP text --------------------------------------------------------------------------------------------------
def busy_memory():
    m = SpatialMemory()
    t = 0.0
    pts = [(0, 0)]
    for i in range(12):  # a long wandering walk
        pts.append((pts[-1][0] + (25 if i % 2 == 0 else -10), pts[-1][1] + (10 if i % 3 else -20)))
    t = walk(m, pts)
    kinds = ["ore:iron", "ore:coal", "ore:gold", "tree:oak", "tree:birch", "stone", "gravel", "sand", "lava", "water", "structure:village", "mob:enderman", "cave", "obsidian"]
    for i, k in enumerate(kinds):
        m.sight("overworld", 10.0 * i, -30.0 + 5 * i, k, t=t, approx=i % 2 == 0, source="spotter")
    for i in range(6):
        m.mark("overworld", 8 * i, 60, "blocked", n=2, t=t)
    m.mark("overworld", 4, 4, "lava", t=t)
    m.note_failure("walk_to:blocked", x=100, z=100)
    m.note_failure("walk_to:timeout", x=100, z=100)
    m.landmarks.append(sp.SpatialLandmark("bed_spawn", 3.0, 64.0, 3.0, "overworld"))
    m.landmarks.append(sp.SpatialLandmark("ow_portal", 40.0, 64.0, 20.0, "overworld"))
    m.landmarks.append(sp.SpatialLandmark("nether_portal", 2.0, 70.0, 1.0, "the_nether"))
    t = walk(m, [pts[-1], (pts[-1][0] + 6, pts[-1][1])] * 8, t0=t, speed=2.0)
    assert m.check_loop() is not None
    return m


def test_map_text_size_bounds_and_contents():
    m = busy_memory()
    text = m.map_text()  # the per-decision compact view
    assert approx_tokens(text) <= 120, approx_tokens(text)
    assert len(text.splitlines()) <= 4
    for needle in ("@ overworld (", "explored(b) from (0,0): ", "frontier (F3 yaw, 0=S 90=W) yaw ", "near: ", "LOOP oscillating"):
        assert needle in text, needle
    for absent in ("dead ends", "routes back", "top-down map", "legend"):
        assert absent not in text, absent
    assert text.split("near: ", 1)[1].count(" yaw ") == 3  # the nearest 3 relevant ones, one per family
    # phase relevance: overworld_kit lists kit resources, never water / sand / caves
    kit = m.map_text(phase="overworld_kit").split("near: ", 1)[1].split("\n", 1)[0]
    assert "water" not in kit and "sand" not in kit and "cave" not in kit
    full = m.map_text(ascii_map=True)  # loop / stall replans and explicit requests only
    assert approx_tokens(full) <= 700, approx_tokens(full)
    for needle in ("dead ends", "nearest seen: ore:iron", "routes back:", "portal links", "loop detail: oscillating", "top-down map, 15x15"):
        assert needle in full, needle
    rows = m.ascii_map()
    assert len(rows) == 15 and all(len(r) == 15 for r in rows) and rows[7][7] == "@"
    assert "legend: @ you" in full and "H bed" not in full.split("legend: ", 1)[1]  # only the symbols on the map


def test_compact_map_without_position_or_history():
    m = SpatialMemory()
    assert m.map_text() == "unknown (no F3 position yet)"
    m.observe_position(0.0, 0.5, 64.0, 0.5, "overworld")
    text = m.map_text()
    assert text.startswith("@ overworld (0,64,0); explored(b) from (0,0): none yet") and approx_tokens(text) <= 60


def test_sector_extent8_and_coverage_apis():
    m = SpatialMemory()
    walk(m, [(0, 0), (0, 64)])  # straight south
    e8 = m.sector_extent8()
    assert e8[0] > 50 and sum(e8[1:]) == 0  # index 0 = S
    assert m.sector_extent(sectors=16)[0] == pytest.approx(e8[0])
    cov = m.chunk_coverage()
    assert (0, 0) in cov and (0, 3) in cov and max(cov.values()) <= 1.0
    assert (0, 1) in m.covered_chunks(min_frac=0.3) and (5, 5) not in m.covered_chunks(min_frac=0.0)
    reg = m.chunk_coverage(chunk_blocks=432)
    assert set(reg) <= {(0, 0), (-1, 0), (0, -1), (-1, -1)} and reg[(0, 0)] < 0.05  # Nether-sized regions: barely touched
    sc = m.sector_coverage(32.0, 0.0, 0.0)
    assert len(sc) == 8 and sc[0] > 0.5 and sc[4] < 0.2  # south seen, north barely (the seen margin)


def test_ascii_map_orientation_north_up_east_right():
    m = SpatialMemory()
    m.observe_position(0.0, 0.5, 64.0, 0.5, "minecraft:overworld")
    m.mark("overworld", 0.5, -7.5, "lava", t=0.0)  # 2 cells north
    m.sight("overworld", 8.5, 0.5, "ore:iron", t=0.0, approx=False)  # 2 cells east
    rows = m.ascii_map(n=7)
    assert rows[3][3] == "@" and rows[1][3] == "L" and rows[3][5] == "I"


# -- skill helpers ------------------------------------------------------------------------------------------------
def test_skill_helpers_are_inert_without_a_memory_and_steer_with_one():
    assert sp.frontier_cardinal({}, 0, 0) is None and sp.unsafe_bearing(None, 0, 0, 0) is None and sp.explored_near({}, 0, 0) == 0
    m = SpatialMemory()
    ex = {sp.EXTRAS_KEY: m}
    m.observe_position(0.0, 0.5, 64.0, 0.5, "minecraft:overworld")
    assert sp.frontier_cardinal(ex, 0.5, 0.5) is None  # nothing known: keep the skill's default
    walk(m, [(0.5, 0.5), (0.5, 40), (0.5, 0.5), (-40, 0.5), (0.5, 0.5)])  # south and west explored
    assert sp.frontier_cardinal(ex, 0.5, 0.5) in (180.0, -90.0)
    m.mark("overworld", 0.5, -6.0, "lava", t=1.0)
    assert sp.unsafe_bearing(ex, 0.5, 0.5, 180.0) is not None
    assert sp.frontier_cardinal(ex, 0.5, 0.5) == -90.0
    # a step-out whose default target lies in explored ground is redirected (never back to the entry)
    alt = sp.step_out_override(ex, (0.5, 0.5), 0.0, (0.5, 30.0), entry=(0.5, 0.5))
    assert alt is not None and alt[0] == -90.0 and "explored" in alt[1]
    assert sp.step_out_override(ex, (0.5, 0.5), -90.0, (432.0, 0.5)) is None  # fresh ground: keep the default


# -- the travelled path across restarts (carry notes) -------------------------------------------------------------
def _saved(trail: list[tuple[float, float, float]], breaks: list[int] = (), dim: str = "the_nether") -> dict:
    return {"dims": {dim: {"trail": [[i, x, y, z] for i, (x, y, z) in enumerate(trail)], "breaks": list(breaks)}}}


def test_a_long_trail_thins_to_a_route_that_keeps_both_ends():
    # live 2026-10-26 i2: 1443 Nether samples portal -> fortress, lost at the restart; the pilot then headed straight
    # for the portal over unexplored ground
    trail = [(-16.0 - i * 0.3, 36.0, 22.0 - i * 0.12) for i in range(1443)]
    r = sp.thin_route(sp.trail_route(_saved(trail)), max_points=40)
    pts = r["the_nether"][0]
    assert len(r["the_nether"]) == 1 and 3 <= len(pts) <= 40
    assert pts[0] == (-16.0, 36.0, 22.0) and pts[-1] == (round(-16.0 - 1442 * 0.3), 36.0, round(22.0 - 1442 * 0.12))
    assert all(math.dist(a, b) >= 16.0 for a, b in zip(pts, pts[1:-1]))


def test_breaks_split_the_route_and_a_restart_at_the_same_spot_continues_it():
    a = [(float(x), 64.0, 0.0) for x in range(0, 100, 2)]
    b = [(float(x), 64.0, 0.0) for x in range(500, 600, 2)]  # after a death: the respawn is elsewhere
    first = sp.trail_route(_saved(a + b, breaks=[len(a)], dim="overworld"))
    assert [len(s) for s in first["overworld"]] == [len(a), len(b)]
    later = sp.trail_route(_saved([(599.0, 64.0, 3.0), (650.0, 64.0, 3.0)], dim="overworld"))
    joined = sp.join_routes(first, later)
    assert len(joined["overworld"]) == 2 and joined["overworld"][-1][-1] == (650.0, 64.0, 3.0)


def test_a_route_round_trips_through_its_text_and_drops_the_oldest_segments_when_over_budget():
    route = {"the_nether": [[(1.0, 2.0, 3.0), (40.0, 2.0, 3.0)], [(-5.0, 70.0, -9.0), (-60.0, 70.0, -9.0)]], "overworld": [[(0.0, 64.0, 0.0), (90.0, 64.0, 0.0)]]}
    text = sp.format_route(route)
    assert text.splitlines() == ["Overworld: 0 64 0 > 90 64 0", "Nether: 1 2 3 > 40 2 3 | -5 70 -9 > -60 70 -9"]
    assert sp.parse_route("PATH (header line)\n" + text) == route
    assert sp.thin_route(route, max_points=2)["the_nether"] == [[(-5.0, 70.0, -9.0), (-60.0, 70.0, -9.0)]]
