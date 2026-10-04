"""Scenario procedures end to end: real RCON bytes to a scripted in-memory world, then the verdict.

Each test scripts only the mechanics its scenario measures (via FakeServer hooks), so it checks
that the procedure issues sane commands, parses the replies and that the evaluation turns the
samples into the right decision. None of these numbers is a validation result.
"""

import math
import random

import pytest

from rsg.core.knowledge import FactBase
from rsg.validation.results import FactDecision
from rsg.validation.scenarios import get_scenario
from rsg.validation.testing import FakeServer, FakeServerController, connected_fake_driver, validator_tokens


async def drive(server, *, body=True, controller=None, data=None):
    _, tokens = validator_tokens()
    drv, act = await connected_fake_driver(server, *tokens, body=body, controller=controller, data=data)
    return drv


async def test_v03_projectile_damage(facts):
    s = FakeServer()

    def shooter(dmg):
        def hook(srv, e):
            def fire(srv2):
                if e in srv2.entities:
                    srv2.damage(dmg(srv2))
            srv.after(10, fire)
        return hook

    s.on_summon("blaze", shooter(lambda srv: 5.0))
    s.on_summon("drowned", shooter(lambda srv: 8.0))  # not scaled by Easy in this scripted world
    drv = await drive(s)
    sc = get_scenario("V03")
    run = await sc.run(drv, params={"projectiles": ["blaze_small_fireball", "drowned_trident"], "timeout_ticks": 40}, facts=facts)
    assert run.status == "completed" and len(run.ok_samples()) == 20
    assert {smp.measured["first_hit_damage"] for smp in run.ok_samples(projectile="blaze_small_fireball")} == {5.0}
    v = sc.evaluate([run], facts)
    assert v.fact("blaze.fireball_damage_easy").decision is FactDecision.VALIDATED and v.fact("blaze.fireball_damage_easy").measured_value == 5.0
    assert v.fact("drowned.trident_damage_normal").measured_value == 8.0
    assert v.fact("damage.projectiles_scaled_by_easy").measured_value is False
    assert v.passed is True
    assert s.difficulty == "easy" and s.rules["naturalRegeneration"] == "true"  # restored afterwards


async def test_v07_crystal_melee(facts):
    s = FakeServer()

    def attack(srv):
        crystals = [e for e in srv.entities if e.type == "minecraft:end_crystal"]
        if not crystals:
            return
        srv.entities.remove(crystals[0])
        x, y, z = (math.floor(v) for v in srv.player.pos)
        srv.damage(1.0 if srv.block(x + 1, y, z) == "minecraft:obsidian" else 33.5)

    s.on_attack = attack
    drv = await drive(s)
    sc = get_scenario("V07")
    run = await sc.run(drv, facts=facts)
    v = sc.evaluate([run], facts)
    f = v.fact("end_crystal.melee_outcome")
    assert f.decision is FactDecision.VALIDATED and f.measured_value == "lethal" and f.agrees_with_recorded
    assert v.details["behind_block"]["classes"] == ["one_damage"] * 3


async def test_v14_boat_fall(facts):
    s = FakeServer()
    unsafe = {12, 13, 49, 51}
    ly = 100

    def board(srv):
        # 1.16.1 records the ride on the player (RootVehicle), never in the boat's Passengers list
        for e in srv.entities:
            if e.type == "minecraft:boat":
                srv.player.vehicle = e.id

    def released(srv, e):
        if e.nbt.get("NoGravity") is False:
            h = round(e.pos[1] - ly)

            def land(srv2):
                srv2.player.pos[1] = float(ly)
                if h in unsafe:
                    srv2.damage(2.0)
            srv.after(8, land)

    s.on_use = board
    s.on_summon("merge:minecraft:boat", released)
    drv = await drive(s)
    sc = get_scenario("V14")
    run = await sc.run(drv, facts=facts)
    v = sc.evaluate([run], facts)
    f = v.fact("boat.fall_immunity_exceptions")
    assert f.decision is FactDecision.VALIDATED and f.measured_value == {"failing": [12, 13, 49, 51], "tested": [5, 60]} and f.agrees_with_recorded
    # heights next to the recorded exceptions are dropped twice
    assert v.passed is True and f.samples_used == 56 + 9 and v.details["repeated_heights"] == [11, 12, 13, 14, 48, 49, 50, 51, 52]


async def test_v14_needs_the_player_seated(facts):
    """A boat whose Passengers list names a player proves nothing (the real game never writes that)."""
    s = FakeServer()

    def fake_passenger(srv):
        for e in srv.entities:
            if e.type == "minecraft:boat":
                e.nbt["Passengers"] = [{"id": "minecraft:player"}]

    s.on_use = fake_passenger
    drv = await drive(s)
    sc = get_scenario("V14")
    run = await sc.run(drv, params={"height_min": 5, "height_max": 7}, facts=facts)
    assert run.samples and all(x.outcome == "invalid" and x.measured["reason"] == "rider not seated" for x in run.samples)


def stronghold_world(srv, seed):
    rng = random.Random(seed)
    phase = rng.random() * 2 * math.pi
    ring = []
    for i in range(3):
        r = 1408 + rng.random() * (2688 - 1408)
        a = phase + i * 2 * math.pi / 3
        ring.append(((int(r * math.cos(a)) >> 4) * 16 + 8, (int(r * math.sin(a)) >> 4) * 16 + 8))
    for i in range(6):
        r = 4352 + rng.random() * 1500
        a = phase + i * math.pi / 3 + 0.3
        ring.append((int(r * math.cos(a)), int(r * math.sin(a))))
    srv.structures["stronghold"] = lambda at, dim: min(ring, key=lambda p: math.hypot(p[0] - at[0], p[1] - at[2]))
    srv.truth = ring[:3]


async def test_v19_stronghold_rings_over_rotated_worlds(facts):
    s = FakeServer()
    ctrl = FakeServerController(s, stronghold_world)
    drv = await drive(s, body=False, controller=ctrl)
    sc = get_scenario("V19")
    run = await sc.run(drv, params={"count": 200}, facts=facts)
    assert ctrl.rotations == 200
    rows = run.ok_samples()
    assert len(rows) == 600  # all three first-ring strongholds of every world
    v = sc.evaluate([run], facts)
    f = v.fact("stronghold.first_ring_radius")
    # the sample envelope is narrower than the band; the validated value is the candidate it fits
    lo, hi = v.details["envelope"]
    assert 1408 - 16 <= lo and hi <= 2688 + 16
    assert f.decision is FactDecision.VALIDATED and f.measured_value == [1408, 2688] and f.agrees_with_recorded is False
    assert "monte_carlo_origin" in v.details


async def test_v19_too_few_worlds_is_inconclusive(facts):
    s = FakeServer()
    drv = await drive(s, body=False, controller=FakeServerController(s, stronghold_world))
    sc = get_scenario("V19")
    run = await sc.run(drv, params={"count": 5}, facts=facts)
    assert sc.evaluate([run], facts).fact("stronghold.first_ring_radius").decision is FactDecision.INCONCLUSIVE


async def test_v17_snowball_blaze(facts):
    s = FakeServer()
    rng = random.Random(3)

    def summoned(srv, e):
        e.nbt["Health"] = 20.0

    def throw(srv):
        for e in list(srv.entities):
            if e.type == "minecraft:blaze":
                e.nbt["Health"] -= 3.0
                if e.nbt["Health"] <= 0:
                    srv.entities.remove(e)
                    if rng.random() < 0.5:
                        srv.add_entity("item", e.pos, e.dim, {"Item": {"id": "minecraft:blaze_rod", "Count": 1}})
                return

    s.on_summon("blaze", summoned)
    s.on_use = throw
    drv = await drive(s)
    sc = get_scenario("V17")
    run = await sc.run(drv, facts=facts)
    assert len(run.ok_samples()) == 20 and all(x.measured["snowballs"] == 7 for x in run.ok_samples())
    v = sc.evaluate([run], facts)
    f = v.fact("blaze.snowball_kill_drops_rod")
    assert f.decision is FactDecision.VALIDATED and f.measured_value is True


async def test_v13_golem_pillar(facts):
    s = FakeServer()

    def summoned(srv, e):
        e.nbt["Health"] = 100.0

    def swing(srv):
        for e in srv.entities:
            if e.type == "minecraft:iron_golem":
                e.nbt["Health"] -= 7.0

    s.on_summon("iron_golem", summoned)
    s.on_attack = swing
    drv = await drive(s)
    sc = get_scenario("V13")
    run = await sc.run(drv, params={"duration_s": 6}, facts=facts)
    v = sc.evaluate([run], facts)
    assert v.fact("golem.safe_pillar_height").measured_value == 3 and v.fact("golem.safe_pillar_height").agrees_with_recorded
    assert v.fact("golem.cannot_attack_above").decision is FactDecision.VALIDATED


def corner_world(*, corner_hits: bool, mob_present: bool = True):
    """A world where a zombie hits when orthogonally adjacent (and through an open corner if ``corner_hits``)."""
    s = FakeServer()

    def tick(srv, t):
        if t % 300:
            return
        px, _, pz = (math.floor(v) for v in srv.player.pos)
        for e in srv.entities:
            if e.type != "minecraft:zombie":
                continue
            ex, ez = math.floor(e.pos[0]), math.floor(e.pos[2])
            orth = abs(ex - px) + abs(ez - pz) == 1
            diag = abs(ex - px) == 1 and abs(ez - pz) == 1
            if orth or (diag and corner_hits):
                srv.damage(2.0)
                return

    def wander(srv, e):
        if not mob_present:
            e.pos[1] += 50  # the mob never stands in its pen

    s.every_tick(tick)
    s.on_summon("zombie", wander)
    return s


async def test_v15_corner_hits(facts):
    s = corner_world(corner_hits=True)
    drv = await drive(s, body=False)
    sc = get_scenario("V15")
    run = await sc.run(drv, facts=facts)
    v = sc.evaluate([run], facts)
    f = v.fact("bug.mc2310_corner_hits")
    assert f.decision is FactDecision.VALIDATED and f.measured_value is True
    assert v.details["zero_hit_configs"] == ["1x1_double_wall", "3x3"] and v.passed is True
    ox, oy, oz = sc.default_params["origin"]
    pens = {x.params["config"]: x.params["pen"] for x in run.samples}
    assert pens["1x1"] == [ox + 1, oy, oz + 1]  # the open corner, diagonally adjacent to the subject
    assert pens["control"] == [ox + 1, oy, oz + 0] and pens["3x3"] == [ox + 3, oy, oz + 3]
    one = next(x for x in run.samples if x.params["config"] == "1x1")
    assert one.measured["mob_present_fraction"] == 1.0 and one.measured["mob_alive_end"] is True


async def test_v15_no_hits_needs_a_hit_control_and_a_penned_mob(facts):
    sc = get_scenario("V15")
    safe = corner_world(corner_hits=False)
    run = await sc.run(await drive(safe, body=False), facts=facts)
    f = sc.evaluate([run], facts).fact("bug.mc2310_corner_hits")
    assert f.decision is FactDecision.VALIDATED and f.measured_value is False  # control hit, mob at the corner, 1x1 unhit
    no_control = await sc.run(await drive(corner_world(corner_hits=False), body=False), params={"configs": ["1x1", "3x3"]}, facts=facts)
    assert sc.evaluate([no_control], facts).fact("bug.mc2310_corner_hits").decision is FactDecision.INCONCLUSIVE
    absent = corner_world(corner_hits=False, mob_present=False)
    absent_run = await sc.run(await drive(absent, body=False), facts=facts)
    assert sc.evaluate([absent_run], facts).fact("bug.mc2310_corner_hits").decision is FactDecision.INCONCLUSIVE


async def test_v08_bed_spawn_and_dusk_over_five_worlds(facts):
    s = FakeServer()
    state = {"spawned": False}

    def use(srv):
        beds = sorted((k for k, b in srv.blocks.items() if b == "minecraft:red_bed"), key=lambda k: k[1])
        if not beds:
            return
        head = beds[-1]
        srv.player.spawn = (head[1], head[2], head[3])
        if srv.daytime % 24000 >= 12542:
            srv.player.sleeping = True

    def night(srv, tick):
        if srv.rules.get("doMobSpawning") == "true" and srv.daytime % 24000 >= 13190 and not state["spawned"]:
            state["spawned"] = True
            srv.add_entity("zombie", [srv.player.pos[0] + 5, srv.player.pos[1], srv.player.pos[2]])

    def reset(srv, seed):
        state["spawned"] = False

    s.on_use = use
    s.every_tick(night)
    ctrl = FakeServerController(s, reset)
    drv = await drive(s, controller=ctrl)
    sc = get_scenario("V08")
    runs = []
    for i in range(5):
        if i:
            await drv.new_world(None)
        runs.append(await sc.run(drv, params={"observe_from": 12990}, facts=facts))
    v = sc.evaluate(runs, facts)
    assert v.fact("bed.daytime_click_sets_spawn").measured_value is True
    sleep = v.fact("daycycle.sleep_window_start_tick")
    assert sleep.decision is FactDecision.VALIDATED and sleep.measured_value == 12542 and sleep.agrees_with_recorded is False
    spawn = v.fact("daycycle.first_outdoor_spawn_tick")
    # a first spawn at 13190 cannot show the deadline is 13188 rather than 13000: the earlier candidate stays
    assert spawn.decision is FactDecision.VALIDATED and spawn.measured_value == 13000
    # watches that started after the earliest candidate cannot see it and do not count
    late = [r.model_copy(update={"samples": tuple(x.model_copy(update={"params": {**x.params, "from": 13100}}) if x.params.get("part") == "first_outdoor_spawn" else x for x in r.samples)}) for r in runs]
    assert sc.evaluate(late, facts).fact("daycycle.first_outdoor_spawn_tick").decision is FactDecision.INCONCLUSIVE


def test_v08_first_spawn_never_moves_later(facts):
    from rsg.validation.results import Sample, ScenarioRun

    sc = get_scenario("V08")

    def runs_with(ticks, start=12000):
        return [ScenarioRun(run_id=f"r{i}", experiment=sc.experiment, validation_id="V08", fact_ids=sc.fact_ids, driver="x", minecraft_version="1.16.1", started_at="2026-10-04T00:00:00Z",
                            world={"seed": i}, samples=(Sample(i=0, params={"part": "first_outdoor_spawn", "from": start}, measured={"first_outdoor": {"day_time": t}}),)) for i, t in enumerate(ticks)]

    for ticks, want in (([13190] * 5, 13000), ([13195, 13300, 13400, 13500, 13600], 13000), ([12950, 13100, 13200, 13300, 13400], 12950)):
        f = sc.evaluate(runs_with(ticks), facts).fact("daycycle.first_outdoor_spawn_tick")
        assert f.decision is FactDecision.VALIDATED and f.measured_value == want
        assert f.measured_value != 13188
    assert sc.evaluate(runs_with([13500] * 5), facts).fact("daycycle.first_outdoor_spawn_tick").decision is FactDecision.INCONCLUSIVE
    assert sc.evaluate(runs_with([13190] * 5, start=13100), facts).fact("daycycle.first_outdoor_spawn_tick").decision is FactDecision.INCONCLUSIVE


async def test_v11_eye_target(facts):
    s = FakeServer()
    target = (88 * 16 + 8, -53 * 16 + 8)
    s.structures["stronghold"] = lambda at, dim: target

    def throw(srv):
        p = srv.player.pos
        eye = srv.add_entity("eye_of_ender", [p[0], p[1] + 1.62, p[2]])
        d = math.hypot(target[0] - p[0], target[1] - p[2])
        sinks = d <= 12 + 1e-6  # vanilla moveTowards: within 12 blocks the eye goes to the target

        def step(srv2, tick, e=eye, born=srv.gametime):
            if e not in srv2.entities:
                return
            age = tick - born
            if age > 40:
                srv2.entities.remove(e)
                return
            dx, dz = target[0] - e.pos[0], target[1] - e.pos[2]
            dist = math.hypot(dx, dz) or 1.0
            stepl = min(0.5, dist)
            e.pos[0] += dx / dist * stepl
            e.pos[2] += dz / dist * stepl
            e.pos[1] += -0.1 if sinks else 0.25

        srv.every_tick(step)

    s.on_use = throw
    drv = await drive(s)
    sc = get_scenario("V11")
    run = await sc.run(drv, facts=facts)
    v = sc.evaluate([run], facts)
    off = v.fact("eye.target_chunk_offset")
    assert off.decision is FactDecision.VALIDATED and off.measured_value == [8, 8] and off.agrees_with_recorded
    sink = v.fact("eye.sink_distance_blocks")
    assert sink.decision is FactDecision.VALIDATED and sink.measured_value == 12
    assert v.passed is True


def _synthetic_loot_facts(facts, table_raw, *, corrupt=False):
    from rsg.core.knowledge import Fact
    from rsg.knowledge.importers.datapack import summarize_loot_table

    value = summarize_loot_table("chests/test_vault", table_raw).model_dump(mode="json")
    if corrupt:
        first = next(iter(value["items"]))
        value["items"][first]["p_any"] = round(value["items"][first]["p_any"] + 0.2, 6)
    synthetic = Fact(
        id="loot.summary.chests.test_vault", title="synthetic", value=value, version="1.16.1",
        source_url="https://example.invalid/loot_tables/chests/test_vault.json", status="calculated",
    )
    keep = [facts.get(i) for i in facts.ids() if not i.startswith("loot.summary.") and i not in ("loot.iron_7plus", "loot.ruined_portal")]
    return FactBase([*keep, synthetic])


TABLE = {"type": "minecraft:chest", "pools": [{"rolls": {"min": 1, "max": 3, "type": "minecraft:uniform"}, "entries": [
    {"type": "minecraft:item", "name": "minecraft:iron_ingot", "weight": 3, "functions": [{"function": "minecraft:set_count", "count": {"min": 1, "max": 4, "type": "minecraft:uniform"}}]},
    {"type": "minecraft:item", "name": "minecraft:bread", "weight": 1},
]}]}


class MappingData:
    def __init__(self, tables):
        self.tables = tables

    def loot_table(self, path):
        return self.tables[path]

    def recipe(self, name):
        raise KeyError(name)


async def test_v21_loot_tables_from_the_data_pack(facts):
    from rsg.validation.driver import OfflineDriver

    sc = get_scenario("V21")
    fb = _synthetic_loot_facts(facts, TABLE)
    run = await sc.run(OfflineDriver(MappingData({"chests/test_vault": TABLE}), game_version="1.16.1", version_source="synthetic data pack"), facts=fb)
    v = sc.evaluate([run], fb)
    f = v.fact("loot.chest_odds_source")
    assert f.decision is FactDecision.VALIDATED and f.measured_value == "use_1_16_1_loot_tables" and v.passed is True
    bad = _synthetic_loot_facts(facts, TABLE, corrupt=True)
    run2 = await sc.run(OfflineDriver(MappingData({"chests/test_vault": TABLE}), game_version="1.16.1"), facts=bad)
    assert sc.evaluate([run2], bad).fact("loot.chest_odds_source").decision is FactDecision.CONFLICTING
    run3 = await sc.run(OfflineDriver(MappingData({}), game_version="1.16.1"), facts=fb)
    assert sc.evaluate([run3], fb).fact("loot.chest_odds_source").decision is FactDecision.INCONCLUSIVE
    from rsg.validation.errors import GameVersionUnverified

    with pytest.raises(GameVersionUnverified):  # an unverified data source measures nothing
        await sc.run(OfflineDriver(MappingData({"chests/test_vault": TABLE})), facts=fb)
    with pytest.raises(GameVersionUnverified):
        await sc.run(OfflineDriver(MappingData({"chests/test_vault": TABLE}), game_version="1.16.5"), facts=fb)


async def test_missing_capability_is_not_configured(facts):
    from rsg.core.errors import NotConfigured
    from rsg.validation.errors import DriverCapabilityMissing

    s = FakeServer()
    drv = await drive(s, body=False)
    for vid in ("V09", "V10", "V20", "V07", "V21"):
        with pytest.raises(DriverCapabilityMissing) as exc:
            await get_scenario(vid).run(drv, facts=facts)
        assert isinstance(exc.value, NotConfigured)


async def test_agent_performed_scenarios_need_a_subject(facts):
    from rsg.core.errors import NotConfigured

    s = FakeServer()
    drv = await drive(s)
    for vid in ("V01", "V06", "V12"):
        sc = get_scenario(vid)
        if vid == "V06":
            s.add_entity("ender_dragon", [0, 70, 0], "minecraft:the_end")
        with pytest.raises(NotConfigured):
            await sc.run(drv, facts=facts)


async def test_procedure_errors_mark_the_run_not_the_fact(facts):
    s = FakeServer()
    s.on_command(r"^data get entity rsg_agent Health$", lambda srv, m: "garbled reply")
    drv = await drive(s)
    sc = get_scenario("V03")
    run = await sc.run(drv, params={"projectiles": ["blaze_small_fireball"], "repeats": 1}, facts=facts)
    assert run.status == "error" and "cannot parse" in (run.notes or "")
    assert all(f.decision is FactDecision.INCONCLUSIVE for f in sc.evaluate([run], facts).facts)
