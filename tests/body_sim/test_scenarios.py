"""The scenario library: every scenario builds, is deterministic, varies by seed and keeps its premise."""

import hashlib
import math

import pytest
from pydantic import TypeAdapter

from rsg.bodies.sim import SCENARIOS, SimHarness, SimTruthView, build_scenario, list_scenarios, parse_scenario_ref
from rsg.core.body import KeyState, LookMode
from rsg.core.observation import CHANNEL_PAYLOAD, ObsChannel
from rsg.core.units import Dimension

REQUIRED = (
    "dusk_on_surface",
    "creeper_at_base",
    "lava_pool_portal_site",
    "booth_barter_site",
    "spawner_bunker_site",
    "stronghold_dig_site",
    "stronghold_portal_room",
    "end_arrival_gap",
    "end_arrival_buried",
    "perched_dragon",
    "death_in_nether_items",
    "death_in_lava",
    "destroyed_chest",
)


def test_required_scenarios_are_registered():
    assert set(REQUIRED) <= set(list_scenarios())
    for name in REQUIRED:
        sc = SCENARIOS[name]
        assert sc.description and callable(sc.success) and callable(sc.metrics)


@pytest.mark.parametrize("name", sorted(set(list_scenarios()) - {"full_run"}))
@pytest.mark.parametrize("seed", [0, 1, 2])
async def test_every_scenario_builds_and_observes_cleanly(name, seed):
    h = await SimHarness.create(name, seed=seed)
    obs = await h.body.capture()
    for ch, r in obs.readings.items():
        if r.known:
            TypeAdapter(CHANNEL_PAYLOAD[ch]).validate_python(r.value)
    assert h.world.scenario_name == name and isinstance(h.world.scenario_meta, dict)
    m = h.metrics()
    assert isinstance(m, dict)
    if name not in ("nether_arrival",):
        assert h.success() is False, f"{name} must not start already solved"
    await h.body.wait_ticks(40)


def _digest(obs) -> str:
    parts = []
    for ch in sorted(obs.readings, key=lambda c: c.value):
        r = obs.readings[ch]
        v = r.value.model_dump(mode="json") if hasattr(r.value, "model_dump") else ([x.model_dump(mode="json") for x in r.value] if isinstance(r.value, tuple) else r.value)
        if ch is ObsChannel.EYE_TRACK and isinstance(v, dict):
            v = {k: x for k, x in v.items() if k != "samples"}
        parts.append((ch.value, r.status.value, v))
    return hashlib.sha256(repr(parts).encode()).hexdigest()


async def _script(name: str, seed: int) -> tuple[list[str], dict]:
    h = await SimHarness.create(name, seed=seed)
    b = h.body
    digests = []
    for i in range(6):
        await b.look((i * 37) % 360 - 180, 10.0, LookMode.ABS)
        await b.move(KeyState(forward=True, sprint=i % 2 == 0), 15)
        await b.attack(3)
        digests.append(_digest(await b.capture()))
    return digests, SimTruthView(h.world).summary()


@pytest.mark.parametrize("name", ["fresh_spawn", "booth_barter_site", "spawner_bunker_site", "end_crystals"])
async def test_same_seed_same_script_same_observations(name):
    a = await _script(name, 3)
    b = await _script(name, 3)
    assert a == b


async def test_different_seeds_differ():
    a = build_scenario("fresh_spawn", 1)
    b = build_scenario("fresh_spawn", 2)
    assert a.profile != b.profile and a.world_spawn != b.world_spawn


def test_scenario_refs_parse():
    assert parse_scenario_ref("booth_barter_site:7?ingots=64&baby=false") == ("booth_barter_site", 7, {"ingots": 64, "baby": False})
    assert parse_scenario_ref("fresh_spawn") == ("fresh_spawn", 0, {})
    w = build_scenario(*parse_scenario_ref("booth_barter_site:7?ingots=64")[:2], **parse_scenario_ref("booth_barter_site:7?ingots=64")[2])
    assert SimTruthView(w).count("minecraft:gold_ingot") == 64
    with pytest.raises(KeyError):
        build_scenario("no_such_scenario")


@pytest.mark.parametrize("seed", range(5))
def test_scenario_premises_hold_across_seeds(seed):
    rules = None
    w = build_scenario("dusk_on_surface", seed)
    assert 11600 <= w.day_time <= 12000 < 12523
    assert SimTruthView(w).count("minecraft:white_bed") == 1

    w = build_scenario("creeper_at_base", seed)
    c = next(m for m in w.mobs("creeper"))
    p = w.player
    assert 8 <= math.hypot(c.x - p.x, c.z - p.z) <= 12.1
    fx, fz = p.facing_vec_horizontal()
    assert fx * (c.x - p.x) + fz * (c.z - p.z) < 0, "the creeper starts behind the player"
    assert p.inventory.offhand.item == "minecraft:shield" and not w.is_day()

    w = build_scenario("lava_pool_portal_site", seed)
    assert w.scenario_meta["sources"] >= int(w.rules.value("portal.frame")["obsidian_without_corners"])
    assert all(w.block_name(Dimension.OVERWORLD, *c) == "minecraft:lava" for c in w.scenario_meta["pool"])
    assert SimTruthView(w).count("minecraft:water_bucket") == 1

    w = build_scenario("booth_barter_site", seed)
    adults = [m for m in w.mobs("piglin") if not m.baby and m.id in w.scenario_meta["piglins"]]
    assert len(adults) >= 3 and SimTruthView(w).wears("minecraft:golden_boots")

    w = build_scenario("spawner_bunker_site", seed)
    sx, sy, sz = w.scenario_meta["spawner"]
    assert w.block_name(Dimension.NETHER, sx, sy, sz) == "minecraft:spawner"
    assert math.dist(w.player.pos, (sx, sy, sz)) <= w.rules.num("spawner.activation_radius")

    w = build_scenario("stronghold_dig_site", seed)
    tx, tz = w.scenario_meta["target"]
    assert 590 <= math.hypot(w.player.x - tx, w.player.z - tz) <= 910
    assert SimTruthView(w).count("minecraft:ender_eye") == 14

    w = build_scenario("stronghold_portal_room", seed)
    assert SimTruthView(w).count("minecraft:ender_eye") >= w.scenario_meta["eyes_needed"]
    assert SimTruthView(w).stronghold_room(0) is not None

    w = build_scenario("end_arrival_gap", seed)
    assert w.player.dim is Dimension.END and 20 <= w.profile.end_arrival.gap <= 30
    w = build_scenario("end_arrival_buried", seed)
    assert w.profile.end_arrival.kind.startswith("buried")

    w = build_scenario("perched_dragon", seed)
    assert w.dragon.phase == "landing" and not [e for e in w.entities.values() if e.kind == "end_crystal" and not e.removed]

    w = build_scenario("death_in_nether_items", seed)
    t = SimTruthView(w)
    assert not t.alive and t.respawn_point is not None
    assert t.ground_count("minecraft:ender_pearl", dim=Dimension.NETHER) == w.scenario_meta["expected"]["minecraft:ender_pearl"]

    w = build_scenario("death_in_lava", seed)
    assert w.player.death.items_lost and not SimTruthView(w).items_on_ground(dim=Dimension.NETHER)

    w = build_scenario("destroyed_chest", seed)
    t = SimTruthView(w)
    assert t.alive and not t.chests_near(Dimension.OVERWORLD, w.player.pos, 6)
    assert t.ground_count("minecraft:ender_pearl") == 12 and t.ground_count("minecraft:blaze_rod") == 7


def test_scenarios_vary_with_the_seed():
    gaps = {build_scenario("end_arrival_gap", s).profile.end_arrival.gap for s in range(8)}
    depths = {build_scenario("end_arrival_buried", s).profile.end_arrival.kind for s in range(8)}
    sizes = {build_scenario("lava_pool_portal_site", s).scenario_meta["sources"] for s in range(8)}
    dists = {round(build_scenario("stronghold_dig_site", s).scenario_meta["start_distance"]) for s in range(5)}
    assert len(gaps) > 2 and len(depths) == 2 and len(sizes) > 1 and len(dists) == 5
