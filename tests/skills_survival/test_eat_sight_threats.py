"""survival.eat, survival.break_line_of_sight and survival.evade_threat on SimBody."""

import pytest

from rsg.bodies.sim import testkit as tk
from rsg.bodies.sim.physics import line_of_sight
from rsg.core.knowledge import FactBase
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Dimension
from rsg.skills.survival import BREAK_LINE_OF_SIGHT, EAT, EVADE_THREAT


# --- eat ----------------------------------------------------------------------------------------------------------------


async def test_eat_to_the_pre_fight_hunger(make_harness, run_skill):
    w = tk.flat_world(seed=4)
    tk.give(w, ("minecraft:bread", 8), ("minecraft:cooked_beef", 3))
    w.player.hunger, w.player.health = 9, 14.0
    h = await make_harness(w)
    out = await run_skill(h, EAT)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert w.player.hunger >= 18  # RiskPolicy.pre_fight_min_hunger (default 18)
    assert any(e.kind.value == "hud_change" for e in out.evidence)
    assert all(d.delta == -1 and d.reason == "motor.eat" for d in out.ledger_deltas)


async def test_eat_respects_a_higher_risk_policy_target(make_harness, run_skill):
    from rsg.core.directive import RiskPolicy

    w = tk.flat_world(seed=4)
    tk.give(w, ("minecraft:bread", 8))
    w.player.hunger = 12
    h = await make_harness(w)
    out = await run_skill(h, EAT, risk_policy=RiskPolicy(pre_fight_min_hunger=20))
    assert out.status is OutcomeStatus.SUCCEEDED and w.player.hunger == 20


async def test_eat_when_already_fed_reports_the_observed_hunger(make_harness, run_skill):
    w = tk.flat_world(seed=4)
    tk.give(w, ("minecraft:bread", 2))
    h = await make_harness(w)
    out = await run_skill(h, EAT, {"before_fight": True})
    assert out.status is OutcomeStatus.FAILED and out.reason == "survival.not_needed" and "nothing to eat" in out.detail
    assert w.player.inventory.count("minecraft:bread") == 2


async def test_eat_without_food(make_harness, run_skill):
    w = tk.flat_world(seed=4)
    w.player.hunger = 10
    h = await make_harness(w)
    out = await run_skill(h, EAT)
    assert out.status is OutcomeStatus.FAILED and out.reason in ("survival.no_food", "motor.no_food"), out.reason


async def test_eat_without_food_says_so_before_the_hostile_check(make_harness, run_skill):
    """C2 / D1 (live, 2026-10-07): with no food at all and the detection channel unknown (no detector
    weights), every eat failed ``perception_unknown`` (9x and 5x), which reads as a perception problem
    worth retrying. A known inventory without food now fails ``survival.no_food`` first."""
    w = tk.flat_world(seed=4)
    w.player.hunger = 10
    w.config = w.config.model_copy(update={"perception_dropout": {"detections": 1.0}})
    h = await make_harness(w)
    out = await run_skill(h, EAT)
    assert out.status is OutcomeStatus.FAILED and out.reason == "survival.no_food", (out.reason, out.detail)


async def test_eat_runs_out_of_food_partway(make_harness, run_skill):
    w = tk.flat_world(seed=4)
    tk.give(w, ("minecraft:bread", 1))
    w.player.hunger = 6
    h = await make_harness(w)
    out = await run_skill(h, EAT)
    assert out.status is OutcomeStatus.PARTIAL and out.reason == "survival.food_exhausted"


async def test_eat_without_food_facts_is_unavailable(make_harness, run_skill):
    w = tk.flat_world(seed=4)
    tk.give(w, ("minecraft:bread", 4))
    w.player.hunger = 10
    h = await make_harness(w)
    h.facts = FactBase.load_core()  # no food.item.* facts: the food table is not configured
    out = await run_skill(h, EAT)
    assert out.status is OutcomeStatus.UNAVAILABLE and out.reason == "core.not_configured"
    assert w.player.inventory.count("minecraft:bread") == 4


async def test_eat_retreats_from_a_zombie_in_reach(make_harness, run_skill):
    w = tk.flat_world(seed=7, day_time=6000)
    tk.give(w, ("minecraft:bread", 6))
    w.player.hunger = 10
    tk.place_player(w, 0.5, 70, 0.5, yaw=180.0)
    z = w.spawn_mob("zombie", Dimension.OVERWORLD, (0.5, 70.0, -1.5), persistent=True)
    h = await make_harness(w)
    out = await run_skill(h, EAT)
    assert z.distance_to(*w.player.pos) > 1.0
    assert out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.FAILED, OutcomeStatus.PARTIAL)
    if out.status is OutcomeStatus.SUCCEEDED:
        assert w.player.hunger >= 18 and "retreated" in out.detail
    else:
        assert out.reason in ("survival.hostile_near", "survival.food_exhausted")


# --- line of sight -------------------------------------------------------------------------------------------------------


def blaze_scene(seed: int):
    """A blaze to the north; a wall segment north-west of the player: one step west is behind it."""
    w = tk.flat_world(seed=seed, dim=Dimension.NETHER, floor="minecraft:netherrack")
    tk.fill(w, -4, 70, -2, 0, 73, -2, "minecraft:netherrack")
    tk.place_player(w, 2.5, 70, 0.5, yaw=180.0)
    tk.give(w, ("minecraft:cobblestone", 16))
    b = w.spawn_mob("blaze", Dimension.NETHER, (-1.5, 71.0, -12.5), persistent=True)
    return w, b


@pytest.mark.parametrize("seed", [1, 2])
async def test_break_line_of_sight_steps_behind_the_wall(make_harness, run_skill, seed):
    w, blaze = blaze_scene(seed)
    h = await make_harness(w)
    assert line_of_sight(w.store(Dimension.NETHER), blaze.eye(), w.player.eye())
    out = await run_skill(h, BREAK_LINE_OF_SIGHT)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert not line_of_sight(w.store(Dimension.NETHER), blaze.eye(), w.player.eye())
    assert any(e.kind.value == "detection" for e in out.evidence)


async def test_break_line_of_sight_without_a_threat(make_harness, run_skill):
    w = tk.flat_world(seed=1)
    h = await make_harness(w)
    out = await run_skill(h, BREAK_LINE_OF_SIGHT)
    assert out.status is OutcomeStatus.FAILED and out.reason == "survival.no_threat"


# --- creeper -----------------------------------------------------------------------------------------------------------


async def test_evade_threat_without_a_threat(make_harness, run_skill):
    w = tk.flat_world(seed=1)
    h = await make_harness(w)
    out = await run_skill(h, EVADE_THREAT)
    assert out.status is OutcomeStatus.FAILED and out.reason == "survival.no_threat"


async def test_evade_a_creeper_on_flat_ground(make_harness, run_skill):
    w = tk.flat_world(seed=3, half=48, day_time=18000)
    tk.place_player(w, 0.5, 70, 0.5, yaw=180.0)
    c = w.spawn_mob("creeper", Dimension.OVERWORLD, (0.5, 70.0, -9.5), persistent=True)
    h = await make_harness(w)
    out = await run_skill(h, EVADE_THREAT, {"watch_s": 5.0})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert not c.removed and c.distance_to(*w.player.pos) >= 14.0
    assert not [d for d in w.player.damage_log if d[1] == "explosion"]


async def test_evade_follows_a_wall_that_blocks_the_flight(make_harness, run_skill):
    """A cliff across the flight line: the blocked heading is remembered and the legs follow
    the wall sideways (the side that gains distance) instead of pushing into it."""
    w = tk.flat_world(seed=5, half=48, day_time=18000)
    tk.fill(w, -30, 70, 7, 30, 72, 7, "minecraft:stone")
    tk.place_player(w, 2.5, 70, 0.5, yaw=180.0)
    c = w.spawn_mob("creeper", Dimension.OVERWORLD, (0.5, 70.0, -9.5), persistent=True)
    h = await make_harness(w)
    out = await run_skill(h, EVADE_THREAT, {"watch_s": 3.0})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert w.player.pos[0] > 6.0  # went east along the wall, away from the creeper's side
    assert not [d for d in w.player.damage_log if d[1] == "explosion"]
    assert c.removed or c.distance_to(*w.player.pos) >= 14.0


def test_flee_memory_and_headings():
    from rsg.core.units import Vec3
    from rsg.skills.survival.threats import _ahead, _FleeMemory

    a = _ahead(Vec3(0.0, 64.0, 0.0), 0.0, 4.0)
    assert abs(a.x) < 1e-9 and abs(a.z - 4.0) < 1e-9  # yaw 0 faces +z
    b = _ahead(Vec3(0.0, 64.0, 0.0), 90.0, 4.0)
    assert abs(b.x + 4.0) < 1e-9 and abs(b.z) < 1e-9  # yaw 90 faces -x
    m = _FleeMemory()
    m.blocked.append((Vec3(0.0, 64.0, 0.0), 10.0))
    assert m.is_blocked(Vec3(1.0, 64.0, 1.0), 30.0)
    assert not m.is_blocked(Vec3(1.0, 64.0, 1.0), 60.0)
    assert not m.is_blocked(Vec3(5.0, 64.0, 0.0), 10.0)  # remembered only where it was blocked


async def test_eat_with_detections_unknown_fails_closed(make_harness, run_skill):
    """The 3-block hostile check cannot run without the detection channel: nothing is eaten."""
    w = tk.flat_world(seed=4)
    tk.give(w, ("minecraft:bread", 8))
    w.player.hunger = 9
    w.config = w.config.model_copy(update={"perception_dropout": {"detections": 1.0}})
    h = await make_harness(w)
    out = await run_skill(h, EAT)
    assert out.status is OutcomeStatus.FAILED and out.reason == "survival.perception_unknown", out.detail
    assert w.player.inventory.count("minecraft:bread") == 8


async def test_cover_needs_a_block_between(monkeypatch):
    """No targeted block is never cover (whatever the range); any shooter in the frame is exposure."""
    from types import SimpleNamespace

    from rsg.core.units import BlockPos, Vec3
    from rsg.skills.survival import sight

    async def no_look(coro):
        return SimpleNamespace(ok=False)

    monkeypatch.setattr(sight, "look_at_point", lambda *a, **k: None)
    monkeypatch.setattr(sight, "run_primitive", no_look)

    class FakeRun:
        mc = SimpleNamespace(eye=lambda p: Vec3(p.x, p.y + 1.62, p.z))

        def __init__(self, snap):
            self._snap = snap

        async def snap(self, *need):
            return self._snap

        def keep(self, r):
            return r

    target = Vec3(40.5, 71.0, 0.5)
    open_air = SimpleNamespace(detections=(), position=Vec3(0.5, 70.0, 0.5), targeted_block=None)
    assert (await sight.covered_from(FakeRun(open_air), target, -90.0))[0] is False
    wall = SimpleNamespace(detections=(), position=Vec3(0.5, 70.0, 0.5), targeted_block=BlockPos(2, 71, 0))
    assert (await sight.covered_from(FakeRun(wall), target, -90.0))[0] is True
    ghast = SimpleNamespace(cls="entity.minecraft.ghast", tags=(), distance_est=60.0)
    seen = SimpleNamespace(detections=(ghast,), position=Vec3(0.5, 70.0, 0.5), targeted_block=BlockPos(2, 71, 0))
    assert (await sight.covered_from(FakeRun(seen), target, -90.0))[0] is False
    unknown = SimpleNamespace(detections=None, position=Vec3(0.5, 70.0, 0.5), targeted_block=BlockPos(2, 71, 0))
    assert (await sight.covered_from(FakeRun(unknown), target, -90.0))[0] is False
