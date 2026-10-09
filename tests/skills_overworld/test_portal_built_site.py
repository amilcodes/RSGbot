"""2026-10-09 [portal-live]: build_portal's built site (``PortalConfig.site_mode`` "build", the default). The terrain
search failed live on every fresh S2 site (v1 a pit under a hill, v2 a river, v3 a forest, v5 a raised tank): it
looked for a frame site the terrain already offered. Now the frame goes on the player's side of the pool, 5 (then 6, 4)
blocks from its edge, facing it, centred on that side; its pad and mould are made whatever the terrain (holes and water
filled, everything in the frame dug), a scoop platform levels the ground between the stands and the pool, and the lava
trips use the stands in front of the frame first. A pool raised above the eye (its surface above the eye at the
player's ground) gets its frame on that ground and is scooped from a step."""

from __future__ import annotations

from types import SimpleNamespace

from rsg.core.units import BlockPos, Vec3
from rsg.motor.geometry import Heading
from rsg.skills.portal.frame import FramePlan, FrameSite, candidate_sites
from rsg.skills.portal.pool import LavaPool, scoop_options, surface_above_eye
from rsg.skills.portal.skills import built_level, platform_cells, pool_sides, site_levels

POOL = LavaPool(cells={BlockPos(x, 64, z) for x in range(0, 5) for z in range(0, 4)})


def test_the_players_side_comes_first():
    assert pool_sides(POOL, Vec3(2.5, 65, 9.0))[0] is Heading.SOUTH
    assert pool_sides(POOL, Vec3(-6.0, 65, 1.0))[0] is Heading.WEST
    assert pool_sides(POOL, Vec3(12.0, 65, -2.0))[0] is Heading.EAST


def test_a_raised_pool_gets_its_frame_on_the_players_ground():
    # the pool's feet level is 65 (lava top 64): a player on ground 2 lower (feet 63) builds there; 1 lower or above: at 65
    assert built_level(65, 63) == 63 and built_level(65, 62) == 62
    assert built_level(65, 64) == 65 and built_level(65, 66) == 65 and built_level(65, 61) == 65
    assert site_levels(65, 63) == [63, 65] and site_levels(65, 64) == [65, 64] and site_levels(65, 67) == [65]


def test_the_scoop_platform_spans_the_frame_up_to_the_lava_margin():
    site = FrameSite(BlockPos(-1, 64, 8), Heading.EAST, Heading.NORTH)  # frame 5 south of the pool's edge (z 3), facing it
    plan = FramePlan(site, reservoir=False)
    cells = platform_cells(plan, POOL, 2.0)
    zs = sorted({feet.z for _, feet, _ in cells})
    assert zs == [5, 6]  # stands at z 7; rows at z 6 (gap 2.5) and z 5 (gap 1.5); z 4 would be within 1.5 b
    assert sorted({feet.x for _, feet, _ in cells}) == list(range(-2, 4))  # the frame's width and one column either side
    assert all(floor.y == 64 and feet.y == 65 and head.y == 66 for floor, feet, head in cells)


def test_a_raised_pool_surface_hides_from_the_ground_stands():
    tank = LavaPool(cells={BlockPos(x, 65, z) for x in range(993, 998) for z in range(1671, 1675)})
    assert surface_above_eye(tank, 64, 1.62)  # live v5: lava 65.85, eye 65.62
    assert not surface_above_eye(tank, 65, 1.62)
    assert scoop_options(tank, feet_y=64, eye_height=1.62, reach=4.3, stand_gap=1.0, here=Vec3(995.5, 64, 1680.5)) == []
    assert scoop_options(tank, feet_y=65, eye_height=1.62, reach=4.3, stand_gap=1.0, here=Vec3(995.5, 65, 1680.5))


def test_built_candidates_face_the_pool_from_the_players_side_and_centre_on_it():
    from rsg.skills.portal.ops import LavaSupply
    from rsg.skills.portal.skills import built_candidates

    pcfg = SimpleNamespace(built_site_rings=(5, 6, 4), built_site_tries=4, stand_front_blocks=1, reservoir_front_blocks=4, pillar_cell_u=1)
    run = SimpleNamespace(pcfg=pcfg, ff=SimpleNamespace(portal_interior=(2, 3)))
    plans = built_candidates(run, POOL, 65, Vec3(9.0, 65, 20.0), LavaSupply.TWO_BUCKETS, 2.5, set())  # type: ignore[arg-type]
    first = plans[0]
    assert first.site.front is Heading.NORTH and first.site.origin.z == 3 + 5  # south side (the player's), ring 5
    b1, b2 = first.at(1, 0, 0), first.at(2, 0, 0)
    assert abs((b1.x + b2.x + 1) / 2.0 - 2.5) == 0.5  # centred on the pool's 5 columns (a 2-wide interior: half a block off), not on the player at x 9
    assert len(plans) == 4 and {p.site.front for p in plans[:2]} == {Heading.NORTH}
    assert candidate_sites(POOL.cells, 65, rings=(5,))  # the same geometry the terrain search uses
