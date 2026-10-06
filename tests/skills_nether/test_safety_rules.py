"""Pure checks of the safety rules added after review (no simulator): the swing lines, blaze
exposure that cannot be timed, the chalice route and pillar, the pie-ray steps, the booth apron,
the bunker exit route, reopening a filled opening during verification, the bastion-type
confidence and the declared gate tags."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from rsg.core.observation import Detection
from rsg.core.ruleset import RunMode
from rsg.core.stamp import Stamp
from rsg.core.testing import make_view
from rsg.core.units import BlockPos, Vec3
from rsg.gates import predicates as gp
from rsg.motor.geometry import Heading
from rsg.skills.nether import NETHER_SKILLS, get_skill
from rsg.skills.nether.barter import apron_cells, site_headings
from rsg.skills.nether.bastion import pillar_height
from rsg.skills.nether.cells import PlanBuilder, keep_open, reopen
from rsg.skills.nether.combat import other_on_line, protected_near_crosshair, protected_near_line
from rsg.skills.nether.events import BastionClassified
from rsg.skills.nether.fortress import thin_route
from rsg.skills.nether.geometry import outside_route, two_cell_plan
from rsg.skills.nether.reading import SightTracker
from rsg.skills.nether.search import _step_directions, border_step
from rsg.skills.nether.signals import EXTRA_BASTION_TYPE, NetherSignals
from rsg.skills.survival.base import SkillFailure

STAMP = Stamp(tick=1, wall=0.0)
TYPES = ["bridge", "housing", "treasure", "stables"]


def det(cls: str, *, yo: float | None = 0.0, po: float | None = 0.0, dist: float | None = None, track: int | None = None, yaw: float | None = None, tags: tuple[str, ...] = ()) -> Detection:
    return Detection(cls=cls, confidence=0.9, yaw_offset_deg=yo, pitch_offset_deg=po, distance_est=dist, track_id=track, world_yaw=yaw, tags=tags)


# --- the line of a swing ---------------------------------------------------------------------------------------------


def test_a_zombified_piglin_in_front_of_the_window_refuses_the_swing():
    blaze = det("entity.minecraft.blaze", yo=2.0, po=-3.0, dist=3.5)
    zp = det("entity.minecraft.zombified_piglin", yo=1.0, po=2.0, dist=1.8)
    assert protected_near_line((blaze, zp), 0.0, 0.0, 3.5, 12.0) is zp
    assert protected_near_crosshair((blaze, zp), blaze, 12.0) is zp
    # beyond the blaze it is never hit (the attack goes to the first entity on the line)
    far = det("entity.minecraft.zombified_piglin", yo=1.0, po=2.0, dist=8.0)
    assert protected_near_line((blaze, far), 0.0, 0.0, 3.5, 12.0) is None
    # off the line: no refusal; in view with unknown offsets: refusal (fail closed)
    aside = det("entity.minecraft.piglin", yo=40.0, po=0.0, dist=2.0)
    assert protected_near_line((blaze, aside), 0.0, 0.0, 3.5, 12.0) is None
    blind = det("entity.minecraft.piglin", yo=None, po=None, dist=2.0)
    assert protected_near_line((blaze, blind), 0.0, 0.0, 3.5, 12.0) is blind


def test_the_first_entity_on_the_line_must_be_the_target():
    blaze = det("entity.minecraft.blaze", yo=2.0, po=-3.0, dist=3.5)
    skel = det("entity.minecraft.wither_skeleton", yo=-1.0, po=1.0, dist=2.0)
    assert other_on_line((blaze, skel), "entity.minecraft.blaze", 3.5, 12.0) is skel
    assert other_on_line((blaze,), "entity.minecraft.blaze", 3.5, 12.0) is None
    # items and blocks are not entities that take the hit
    rod = det("item.minecraft.blaze_rod", yo=0.0, po=0.0, dist=1.0)
    assert other_on_line((blaze, rod), "entity.minecraft.blaze", 3.5, 12.0) is None


# --- blaze exposure -----------------------------------------------------------------------------------------------------


def test_untracked_blazes_are_timed_from_the_facing_or_fail_closed():
    tr = SightTracker("entity.minecraft.blaze")
    tr.update(0, [det("entity.minecraft.blaze", yo=10.0, dist=5.0)], facing_yaw=30.0)
    tr.update(20, [det("entity.minecraft.blaze", yo=-5.0, dist=5.2)], facing_yaw=46.0)  # the same bearing, 41 vs 40
    assert tr.longest(20) == 20 and not tr.blind
    # no track id, no world yaw and no facing: the exposure cannot be timed
    tr.update(30, [det("entity.minecraft.blaze", yo=0.0, dist=5.0)], facing_yaw=None)
    assert tr.blind
    tr.update(40, [], facing_yaw=None)
    assert not tr.blind


# --- the chalice ----------------------------------------------------------------------------------------------------------


def test_outside_route_keeps_off_the_bastion():
    centre = Vec3(0.0, 64.0, 0.0)
    goal = Vec3(-6.0, 64.0, 0.0)  # the chalice stand on the west side
    # coming from the west: straight in
    assert outside_route(Vec3(-40.0, 64.0, 0.0), goal, centre, 24.0) == [goal]
    # coming from the east: round the ring, never through the middle
    route = outside_route(Vec3(40.0, 64.0, 3.0), goal, centre, 24.0)
    assert route[-1] == goal and len(route) > 2
    for p in route[:-1]:
        assert p.horizontal_distance(centre) >= 24.0 - 1e-6
    # unknown centre: straight
    assert outside_route(Vec3(40.0, 64.0, 0.0), goal, None, 24.0) == [goal]


def test_pillar_height_never_below_the_anti_melee_height():
    assert pillar_height(0, 3) == 3  # gold at the feet: still three up
    assert pillar_height(-2, 3) == 3
    assert pillar_height(3, 3) == 3
    assert pillar_height(4, 3) == 4  # up to the gold level
    assert pillar_height(9, 3) == 5  # bounded: higher gold is within reach


# --- the pie-ray --------------------------------------------------------------------------------------------------------


def test_border_steps_cross_one_chunk_border():
    p = Vec3(0.5, 64.0, 0.5)
    assert border_step(p, 1, 0) == Vec3(16.5, 64.0, 0.5)
    assert border_step(p, -1, 0) == Vec3(-0.5, 64.0, 0.5)
    assert border_step(p, 0, 1) == Vec3(0.5, 64.0, 16.5)
    assert border_step(Vec3(-3.0, 64.0, 20.0), -1, -1) == Vec3(-16.5, 64.0, 15.5)
    dirs = _step_directions()
    assert len(dirs) == 8 and [(dx, dz) for dx, dz, _ in dirs[:4]] == [(0, 1), (-1, 0), (0, -1), (1, 0)]
    east = next(y for dx, dz, y in dirs if (dx, dz) == (1, 0))
    assert east == Heading.EAST.yaw


# --- the booth --------------------------------------------------------------------------------------------------------


def test_booth_apron_and_headings():
    plan = two_cell_plan(BlockPos(0, 64, 0), Heading.EAST, "back", "window")
    floor, landing = apron_cells(plan, 3)
    assert BlockPos(0, 63, 0) in floor and BlockPos(-1, 63, 0) in floor  # under both columns
    assert {BlockPos(x, 63, z) for x in (1, 2, 3) for z in (-1, 0, 1)} <= set(floor)
    assert {BlockPos(x, 64, z) for x in (2, 3) for z in (-1, 0, 1)} == set(landing)
    hs = site_headings(-80.0)
    assert hs[0] is Heading.EAST and Heading.WEST not in hs and len(hs) == 3


# --- the bunker exit -------------------------------------------------------------------------------------------------------


def test_thin_route_keeps_leg_spacing_and_the_end():
    pts = [Vec3(float(x) * 0.5, 64.0, 0.0) for x in range(13)]
    out = thin_route(pts, 2.5)
    assert out[0] == pts[0] and out[-1] == pts[-1]
    assert all(a.horizontal_distance(b) >= 2.5 - 1e-9 for a, b in zip(out[:-2], out[1:-1]))


# --- reopening a filled opening ----------------------------------------------------------------------------------------


class FakeBuilder:
    """Just the parts of the survival Builder that verification touches (the lava refusal included)."""

    def __init__(self, state: dict[BlockPos, bool], body: set[BlockPos]) -> None:
        self.state = dict(state)
        self.lava: set[BlockPos] = set()
        self.body = body
        self.placed: list[BlockPos] = []
        self.broken: list[BlockPos] = []
        self.cells = SimpleNamespace(ids={})

    async def feet(self):  # noqa: ANN201
        return None, Vec3(0.5, 64.0, 0.5), BlockPos(0, 64, 0)

    def body_at(self, feet: Vec3) -> set[BlockPos]:
        return self.body

    def solid(self, cell: BlockPos) -> bool | None:
        return self.state.get(cell)

    async def probe(self, cell: BlockPos, *, refresh: bool = False) -> bool | None:
        return self.state.get(cell)

    async def clear(self, cell: BlockPos, *, tool: str | None = None) -> None:
        if cell in self.lava:
            raise SkillFailure("survival.lava_in_plan", f"lava in {cell}")
        self.state[cell] = False
        self.broken.append(cell)


async def test_a_filled_opening_is_reopened_not_reported_as_lava():
    plan = two_cell_plan(BlockPos(0, 64, 0), Heading.EAST, "back", "doorway")
    state = {c: True for c in plan.solid}
    state.update({c: False for c in plan.open})
    door = BlockPos(1, 64, 0)
    assert door in plan.open
    state[door] = True  # something filled the doorway since the build
    fb = FakeBuilder(state, {BlockPos(0, 64, 0), BlockPos(0, 65, 0)})
    pb = PlanBuilder(SimpleNamespace(), plan, materials=("minecraft:cobblestone",), builder=fb)  # type: ignore[arg-type]
    res = await pb.verify()
    assert res.verified, (res.leaks, res.unverified)
    assert door in fb.broken and door in fb.lava  # the marker is back after the break
    # a cell the solver saw real lava in is never lifted
    fb2 = FakeBuilder({door: True}, set())
    fb2.lava.add(door)
    added = keep_open(fb2, [door])  # type: ignore[arg-type]
    assert added == set()
    with pytest.raises(SkillFailure):
        await reopen(fb2, door, added)  # type: ignore[arg-type]


# --- the bastion type signal ----------------------------------------------------------------------------------------------


def test_a_low_confidence_bridge_call_never_opens_the_gates():
    sig = NetherSignals()
    sig.on_event(BastionClassified(skill="nether.bastion_classify", bastion_type="bridge", confident=False, rampart_count=2, has_bridge=True, confidence=0.45))
    r = sig.readings(None, None, STAMP)[EXTRA_BASTION_TYPE]
    assert r.value == "bridge" and r.confidence == pytest.approx(0.45)
    view = make_view(RunMode.OFFLINE_SIM, extras={EXTRA_BASTION_TYPE: r})
    assert gp.bastion_is_stables(view, {"bastion_types": TYPES, "min_confidence": 0.8}) is None  # unknown: stays closed
    sig.on_event(BastionClassified(skill="nether.bastion_classify", bastion_type="stables", confident=False, rampart_count=3, has_bridge=False, confidence=0.4))
    view = make_view(RunMode.OFFLINE_SIM, extras=sig.readings(None, None, STAMP))
    assert gp.bastion_is_stables(view, {"bastion_types": TYPES, "min_confidence": 0.8}) is True  # any Stables reading closes
    sig.on_event(BastionClassified(skill="nether.bastion_classify", bastion_type="bridge", confident=True, rampart_count=2, has_bridge=True, confidence=0.9))
    view = make_view(RunMode.OFFLINE_SIM, extras=sig.readings(None, None, STAMP))
    assert gp.bastion_is_stables(view, {"bastion_types": TYPES, "min_confidence": 0.8}) is False


# --- declared tags -----------------------------------------------------------------------------------------------------------


def test_tags_cover_what_the_skills_can_do():
    # walking closer to read a bastion approaches its piglins: boots first
    assert "approach_piglins" in get_skill("nether.bastion_classify").spec.gate_tags
    # the approach and the build swing at a blaze within reach outside the bunker (self-defence):
    # declared, so gate.blaze.doorway_only and gate.lava.no_fight_with_lava_behind can act on them
    for name in ("nether.fortress_approach", "nether.spawner_bunker"):
        assert {"melee", "combat", "fight_blaze_open"} <= set(get_skill(name).spec.gate_tags), name
    # nothing else here fights a blaze
    for s in NETHER_SKILLS:
        if s.spec.name not in ("nether.fortress_approach", "nether.spawner_bunker"):
            assert "fight_blaze_open" not in s.spec.gate_tags, s.spec.name
