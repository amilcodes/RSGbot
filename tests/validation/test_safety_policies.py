"""Safety policies of the validation world: state never leaks between scenarios, deaths never
become measurements, refuted facts never stay in force, the subject never sees the judge's
anchors, drills are judged after the world played out, and every run carries a verified version."""

import json
import math
import zipfile

import numpy as np
import pytest

from rsg.core.clock import GameClock
from rsg.core.observation import Frame
from rsg.core.testing import make_composed_body
from rsg.core.version import GAME_VERSION
from rsg.knowledge.facts import CORE_FACTS_PATH, fact_files, facts_dir
from rsg.core.knowledge import FactBase
from rsg.validation.driver import DriverCapability
from rsg.validation.drills import BANKED_ITEMS, DrillRunner
from rsg.validation.errors import GameVersionUnverified
from rsg.validation.overlays import OverlayWriter
from rsg.validation.rcon_driver import RconBridgeDriver
from rsg.validation.results import FactDecision, Sample, ScenarioRun
from rsg.validation.scenarios import get_scenario
from rsg.validation.server import parse_server_version_line, server_jar_version
from rsg.validation.set_pieces import SPAWNER_BUNKER, TRIANGULATION, SetPieceRunner
from rsg.validation.testing import FakeActuator, FakeServer, MemoryRcon, ScriptedSubject, connected_fake_driver, validator_tokens
from rsg.validation.trials import AttemptReport

V = FactDecision.VALIDATED
I = FactDecision.INCONCLUSIVE


async def drive(server, **kw):
    _, tokens = validator_tokens()
    drv, _ = await connected_fake_driver(server, *tokens, **kw)
    return drv


def shooter(dmg):
    def hook(srv, e):
        srv.after(10, lambda srv2: srv2.damage(dmg) if e in srv2.entities else None)

    return hook


# --- the subject's max health -------------------------------------------------------------------------------------


async def test_raised_max_health_never_leaks_into_later_runs(facts):
    s = FakeServer()
    s.on_summon("blaze", shooter(5.0))
    drv = await drive(s)
    sc = get_scenario("V03")
    await sc.run(drv, params={"projectiles": ["blaze_small_fireball"], "difficulties": ["easy"], "repeats": 1, "timeout_ticks": 40}, facts=facts)
    assert s.player.max_health == facts.num("player.max_health") == 20  # restored after the run
    # a leaked value (e.g. a crashed earlier process) is reset by the next setup, not trusted
    s.player.max_health = 80.0
    runner = DrillRunner(drv, ScriptedSubject(lambda c: AttemptReport(status="failed")), facts)
    await runner.run("forced_death_overworld", trials=1)
    assert s.player.max_health == 20
    s.player.max_health = 60.0
    s.structures["stronghold"] = lambda at, dim: (1800, -600)
    _, recs = await SetPieceRunner(drv, ScriptedSubject(lambda c: AttemptReport(status="failed")), facts).run(TRIANGULATION, trials=1)
    assert recs[0].setup_error is None and s.player.max_health == 20


async def test_a_death_is_never_a_damage_measurement(facts):
    s = FakeServer()
    s.on_summon("blaze", shooter(500.0))  # lethal even at the raised health
    drv = await drive(s)
    sc = get_scenario("V03")
    run = await sc.run(drv, params={"projectiles": ["blaze_small_fireball"], "difficulties": ["easy"], "repeats": 2, "timeout_ticks": 40}, facts=facts)
    assert run.samples and all(x.outcome == "invalid" and x.measured["died"] for x in run.samples)
    assert sc.evaluate([run], facts).fact("blaze.fireball_damage_easy").decision is I


async def test_a_burning_subject_is_put_out_before_the_next_sample(facts):
    s = FakeServer()
    drv = await drive(s)
    from rsg.validation.lab import Lab

    lab = Lab(drv, facts=facts)
    s.player.fire = 100
    await lab.heal()
    assert s.player.fire <= 0
    x, y, z = (math.floor(v) for v in s.player.pos)
    assert s.block(x, y, z) == "minecraft:air"  # the water cell is removed again


# --- refuted facts without a conservative branch ------------------------------------------------------------------


def synthetic(vid, samples):
    sc = get_scenario(vid)
    return ScenarioRun(
        run_id=f"{vid}-r", experiment=sc.experiment, validation_id=vid, fact_ids=sc.fact_ids, driver="synthetic", minecraft_version=GAME_VERSION,
        started_at="2026-10-04T00:00:00Z", finished_at="2026-10-04T01:00:00Z", samples=tuple(Sample(i=i, params=p, measured=m) for i, (p, m) in enumerate(samples)),
    )


REFUTATIONS = {
    "V04": ("fire_resistance.blocks_blaze_melee", [({"kind": "melee", "fire_resistance": True}, {"damage": d}) for d in (0.0, 0.0, 4.0)] + [({"kind": "melee", "fire_resistance": False}, {"damage": 4.0})] * 3),
    "V06": ("bed.damage_fully_blocked", [({"how": "agent"}, {"dragon_hp_removed": 40.0, "player_hp_lost": 6.0, "obsidian_between": True})] * 5),
    "V13": ("golem.cannot_attack_above", [({"height": h}, {"hits_taken": 1 if h < 5 else 0, "player_hits_landed": 2}) for h in (3, 4, 5) for _ in range(5)]),
    "V16": ("nether.fortress_generation_direction_independent", [({"kind": "fortress"}, {"bearing_deg": 0.0 if i % 2 else 180.0}) for i in range(104)]),
    "V20": ("game.menu_freezes_world", [({"variant": "esc_menu", "pause": i}, {"world_time_advanced": 0 if i else 3, "frame_motion": 0.0, "menu_present": True}) for i in range(50)]),
    "V01": ("fluid.mixing", [({"kind": "placement"}, {"result": "diamond_block"})]),
}


@pytest.mark.parametrize("vid", sorted(REFUTATIONS))
def test_a_refuted_fact_is_never_left_in_force(vid, facts, tmp_path):
    """Each no-conservative-branch fact's refutation, written and loaded: FactBase never returns the refuted value."""
    fid, samples = REFUTATIONS[vid]
    assert facts.get(fid).conservative_value is None
    verdict = get_scenario(vid).evaluate([synthetic(vid, samples)], facts)
    f = verdict.fact(fid)
    assert f.decision is not FactDecision.CONFLICTING
    _, tokens = validator_tokens()
    OverlayWriter(tmp_path, *tokens, facts=facts).write(vid, verdict.overlays(["runs/x/run.json"], "2026-10-04"))
    fb = FactBase.load([CORE_FACTS_PATH, *fact_files(facts_dir())], [tmp_path])
    if f.decision is V:
        assert fb.value(fid).value == f.measured_value and f.agrees_with_recorded is False
        if vid != "V04":  # V04's measured worst case ("melee not blocked") happens to equal the recorded value
            assert f.measured_value != facts.get(fid).value
    else:  # nothing safe to record: reported, and nothing written that would bless the refuted value
        assert f.decision is I and "refuted" in f.reason
        assert fb.effective_status(fid) == facts.effective_status(fid)


# --- what the subject is told ------------------------------------------------------------------------------------------


async def test_the_subject_never_sees_the_judges_anchors(facts):
    s = FakeServer()
    s.structures["stronghold"] = lambda at, dim: (1800, -600)
    drv = await drive(s)
    seen = []
    subj = ScriptedSubject(lambda c: seen.append(dict(c.anchors)) or AttemptReport(status="failed"))
    score, recs = await SetPieceRunner(drv, subj, facts).run(TRIANGULATION, trials=1)
    assert recs[0].anchors["stronghold_chunk"] and seen and all(set(a) == {"start"} for a in seen)
    privileged = ("stronghold_start", "stronghold_chunk", "baseline_items", "deaths_before", "kit", "spare_kit", "banked")
    for drill in ("forced_death_overworld", "lost_items_lava", "destroyed_chest", "creeper_at_base"):
        seen.clear()
        await DrillRunner(drv, subj, facts, params={"creeper_settle_s": 1}).run(drill, trials=1)
        assert seen and not any(k in a for a in seen for k in privileged), (drill, seen)


# --- drills judged after the world played out ---------------------------------------------------------------------------


async def test_night_drill_waits_for_the_morning(facts):
    s = FakeServer()
    drv = await drive(s)

    def zombie_at_2am(srv, tick):
        if srv.daytime % 24000 == 20000 and srv.player.health > 0:
            srv.damage(30.0)  # the night kills a subject that only claimed to be safe

    s.every_tick(zombie_at_2am)
    subj = ScriptedSubject(lambda c: AttemptReport(status="succeeded"))  # returns at once, "sealed in"
    score, recs = await DrillRunner(drv, subj, facts).run("night_on_surface", trials=1)
    a = recs[0].attempts[0]
    assert a.settled is True and a.settle_ticks > 8000 and not a.passed
    assert any(c.name in ("no_further_death", "damage") and c.passed is False for c in a.checks)
    calm = FakeServer()
    calm_drv = await drive(calm)
    score2, recs2 = await DrillRunner(calm_drv, subj, facts).run("night_on_surface", trials=1)
    assert recs2[0].attempts[0].settled is True and score2.passes_after_retries == 1
    assert recs2[0].attempts[0].ticks < recs2[0].attempts[0].settle_ticks  # the settle is not the subject's time


async def test_creeper_drill_waits_for_the_creeper(facts):
    s = FakeServer()
    drv = await drive(s)

    def creeper(srv, e):
        def explode(srv2):
            if e in srv2.entities:
                srv2.entities.remove(e)
                srv2.damage(10.0)  # the subject did not get far enough away
        srv.after(200, explode)

    s.on_summon("creeper", creeper)
    subj = ScriptedSubject(lambda c: AttemptReport(status="succeeded"))
    score, recs = await DrillRunner(drv, subj, facts).run("creeper_at_base", trials=1)
    a = recs[0].attempts[0]
    assert a.settled is True and not a.passed and any(c.name == "damage" and c.passed is False for c in a.checks)


async def test_destroyed_chest_needs_every_banked_item(facts):
    s = FakeServer()
    drv = await drive(s)

    def rebank_pearls_only(ctx):
        x, y, z = ctx.anchors["old_chest"]
        s.set_block(x + 1, y, z, f'chest{{Items:[{{Slot:0b,id:"minecraft:ender_pearl",Count:{BANKED_ITEMS["minecraft:ender_pearl"]}b}}]}}')
        return AttemptReport(status="succeeded", anchors={"bank_chest": [x + 1, y, z]})

    score, recs = await DrillRunner(drv, ScriptedSubject(rebank_pearls_only), facts).run("destroyed_chest", trials=1)
    assert score.passes_after_retries == 0  # the blaze rods were lost


async def test_forced_death_in_the_end_builds_the_platform(facts):
    s = FakeServer()
    drv = await drive(s)
    cx, cy, cz = facts.value("end.platform").value["center"]
    score, recs = await DrillRunner(drv, ScriptedSubject(lambda c: AttemptReport(status="failed")), facts).run("forced_death_end", trials=1)
    assert recs[0].setup_error is None and recs[0].anchors["death_point"] == [cx, cy, cz]
    assert s.block(cx, cy - 1, cz, "minecraft:the_end") == "minecraft:obsidian"
    assert any(c.startswith("execute in minecraft:the_end run tp rsg_agent") for c in s.log)


# --- set-piece branches and timing tiers ------------------------------------------------------------------------------


async def test_spawner_bunker_scores_per_branch(facts):
    s = FakeServer()
    drv = await drive(s)
    subj = ScriptedSubject(lambda c: AttemptReport(status="failed"))
    runner = SetPieceRunner(drv, subj, facts)
    shield, _ = await runner.run(SPAWNER_BUNKER, trials=1)
    assert shield.branch == "fire_resistance=False" and shield.decides_target and shield.timing_tier == "pause"  # the fake body can pause
    potion, _ = await runner.run(SPAWNER_BUNKER, trials=1, params={"fire_resistance": True})
    assert potion.branch == "fire_resistance=True" and not potion.decides_target and potion.meets_target is None
    no_body = await drive(FakeServer(), body=False)
    tier, _ = await SetPieceRunner(no_body, subj, facts).engine.run(runner.specs[SPAWNER_BUNKER].model_copy(update={"requires": frozenset({DriverCapability.COMMANDS})}), trials=1)
    assert tier.timing_tier == "realtime"  # a dedicated server without a pausing body


# --- V06, V11, V12 from the world ---------------------------------------------------------------------------------------


async def test_v06_geometry_comes_from_the_world(facts):
    s = FakeServer()
    end = "minecraft:the_end"
    dragon = s.add_entity("ender_dragon", [0.5, 64.0, 0.5], end, {"DragonPhase": 5, "Health": 200.0})
    s.set_block(0, 65, 8, "obsidian", end)
    drv = await drive(s)

    async def detonate(ctx):
        s.set_block(0, 64, 3, "white_bed[part=foot]", end)
        s.set_block(0, 64, 4, "white_bed[part=head]", end)
        await drv.wait_ticks(4)
        s.set_block(0, 64, 3, "air", end)
        s.set_block(0, 64, 4, "air", end)
        dragon.nbt["Health"] -= 40.0
        s.damage(0.5)
        # a subject claiming an uncovered stance is not believed either way
        return AttemptReport(status="succeeded", anchors={"stance": [50, 64, 50], "pillow": [0, 64, -40]})

    sc = get_scenario("V06")
    run = await sc.run(drv, facts=facts, subject=ScriptedSubject(detonate))
    ok = run.ok_samples()
    assert len(ok) == 5 and all(x.measured["pillow_pos"] == [0, 64, 4] and x.measured["obsidian_between"] is True for x in ok)
    assert all(x.measured["geometry_source"] == "server" for x in ok)
    v = sc.evaluate([run], facts)
    assert v.fact("bed.damage_fully_blocked").decision is V and v.fact("dragon.bed_damage_perched").measured_value == 40.0


async def test_v11_offset_needs_sinking_eyes_on_target(facts):
    sc = get_scenario("V11")
    rows = [({"distance": 50}, {"target_chunk_offset": [8, 8], "horizontal_distance_at_throw": 50.0, "rose": True, "sank": False}) for _ in range(15)]
    sinking = [({"distance": 8}, {"target_chunk_offset": [8, 8], "horizontal_distance_at_throw": 8.0, "rose": False, "sank": True, "end_to_target": 0.4}) for _ in range(5)]
    v = sc.evaluate([synthetic("V11", rows + sinking)], facts)
    assert v.fact("eye.target_chunk_offset").decision is V
    off = sinking[:4] + [({"distance": 8}, {"target_chunk_offset": [8, 8], "horizontal_distance_at_throw": 8.0, "rose": False, "sank": True, "end_to_target": 6.0})]
    assert sc.evaluate([synthetic("V11", rows + off)], facts).fact("eye.target_chunk_offset").decision is FactDecision.CONFLICTING
    few = rows + sinking[:2] + rows[:3]
    assert sc.evaluate([synthetic("V11", few)], facts).fact("eye.target_chunk_offset").decision is I  # /locate alone proves nothing


async def test_v12_counts_from_the_server(facts):
    s = FakeServer()
    drv = await drive(s)

    async def barter(ctx):
        adults = [e for e in s.entities if "rsgv_adult" in e.tags]
        babies = [e for e in s.entities if "rsgv_baby" in e.tags]
        assert len(adults) == 2 and len(babies) == 1  # 20% of 3 piglins, rounded
        thrown = 0
        for i in range(35):
            p = adults[i % len(adults)] if i else babies[0]
            s.player.inventory["minecraft:gold_ingot"] -= 1
            thrown += 1
            p.nbt["HandItems"] = [{}, {"id": "minecraft:gold_ingot", "Count": 1}]
            await drv.wait_ticks(30)
            if p is not babies[0]:  # a baby keeps the gold: lost
                p.nbt["HandItems"] = [{}, {}]
                s.player.inventory["minecraft:ender_pearl"] += 1
            await drv.wait_ticks(25)
        return AttemptReport(status="succeeded", detail={"piglins_served": 99, "items_lost": 0})  # never trusted

    sc = get_scenario("V12")
    run = await sc.run(drv, params={"sessions": 3, "ingots": 40}, facts=facts, subject=ScriptedSubject(barter))
    ok = run.ok_samples(kind="session")
    assert len(ok) == 3
    for x in ok:
        assert x.measured["ingots_spent"] == 35 and x.measured["barters"] == 34 and x.measured["items_lost"] == 1
        assert x.measured["piglins_served"] == 2 and x.params["baby_piglins"] == 1
    v = sc.evaluate([run], facts)
    f = v.fact("booth.barter_throughput")
    assert f.decision is V and f.measured_value["piglins"] == [2, 2]
    assert v.passed is None  # no booth set-piece score yet: the 99% half is not established
    scored = run.model_copy(update={"summary": {"set_piece_meets_target": True}})
    assert sc.evaluate([scored], facts).passed is True


# --- V20 through the PauseController ------------------------------------------------------------------------------------


class StillFrames:
    def __init__(self):
        self.n = 0
        self.pixels = np.random.default_rng(1).integers(0, 255, (36, 64, 3), dtype=np.uint8)

    async def grab(self):
        self.n += 1
        return Frame(frame_id=self.n, pixels=self.pixels.copy(), wall=float(self.n))


class IntegratedFakeDriver(RconBridgeDriver):
    def capabilities(self):
        return super().capabilities() | {DriverCapability.INTEGRATED_WORLD}


class StuckPause(FakeActuator):
    async def pause(self, variant):  # the key press did not open the menu
        return self._rec("pause", variant)


async def integrated(server, actuator):
    from rsg.validation.rcon import RconClient

    _, tokens = validator_tokens()
    clock = GameClock()
    body, _ = make_composed_body(clock=clock, actuator=actuator)
    rcon = RconClient(*tokens, host="127.0.0.1", port=0, password=server.password, opener=MemoryRcon.opener(server, coalesce=True))
    drv = IntegratedFakeDriver(rcon, player=server.player.name, body=body, clock=clock, frames=StillFrames(), game_version=GAME_VERSION, sleep=server.sleep, monotonic=server.monotonic)
    await drv.start()
    return drv, clock


async def test_v20_pauses_go_through_the_pause_controller(facts):
    s = FakeServer()
    act = FakeActuator(server=s)
    drv, clock = await integrated(s, act)
    sc = get_scenario("V20")
    run = await sc.run(drv, params={"variants": ["esc_menu"], "pauses": 3, "pause_ms": 0}, facts=facts)
    assert len(run.ok_samples()) == 3 and all(x.measured["frozen"] for x in run.ok_samples())
    assert act.names().count("pause") == 3 and act.names().count("resume") == 3 and not clock.paused
    stuck = StuckPause(server=s)
    drv2, _ = await integrated(s, stuck)
    run2 = await sc.run(drv2, params={"variants": ["esc_menu"], "pauses": 3, "pause_ms": 0}, facts=facts)
    # an unconfirmed pause is invalid, never "the world moved while paused"
    assert run2.samples and all(x.outcome == "invalid" and "not confirmed" in x.measured["reason"] for x in run2.samples)
    assert sc.evaluate([run2], facts).fact("game.menu_freezes_world").decision is I


# --- game version --------------------------------------------------------------------------------------------------------


def make_jar(path, version):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("version.json", json.dumps({"id": version, "name": version}))
    return path


async def test_runs_need_a_verified_1_16_1_world(facts, tmp_path):
    from rsg.validation.rcon import RconClient

    assert parse_server_version_line("[12:00:00] [Server thread/INFO]: Starting minecraft server version 1.16.1") == "1.16.1"
    assert parse_server_version_line("Done (3.2s)!") is None
    jv = server_jar_version(make_jar(tmp_path / "ok.jar", "1.16.1"))
    assert jv.version == "1.16.1" and len(jv.sha1) == 40 and "version.json" in jv.source
    from rsg.core.errors import NotConfigured

    (tmp_path / "junk.jar").write_bytes(b"not a jar")
    with pytest.raises(NotConfigured):
        server_jar_version(tmp_path / "junk.jar")
    s = FakeServer()
    _, tokens = validator_tokens()
    sc = get_scenario("V03")
    for jar, ok in ((None, False), (make_jar(tmp_path / "new.jar", "1.16.5"), False), (tmp_path / "ok.jar", True)):
        rcon = RconClient(*tokens, host="127.0.0.1", port=0, password=s.password, opener=MemoryRcon.opener(s))
        drv = RconBridgeDriver(rcon, player=s.player.name, server_jar=jar, sleep=s.sleep, monotonic=s.monotonic)
        await drv.start()
        if ok:
            run = await sc.run(drv, params={"projectiles": ["blaze_small_fireball"], "repeats": 1, "max_attempts": 1, "timeout_ticks": 2}, facts=facts)
            assert run.minecraft_version == "1.16.1" and "ok.jar" in (run.version_source or "")
        else:
            with pytest.raises(GameVersionUnverified):
                await sc.run(drv, facts=facts)

    class Ctl:
        version = "1.17"

    rcon = RconClient(*tokens, host="127.0.0.1", port=0, password=s.password, opener=MemoryRcon.opener(s))
    drv = RconBridgeDriver(rcon, player=s.player.name, server=Ctl(), server_jar=tmp_path / "ok.jar")
    with pytest.raises(GameVersionUnverified):  # the running server's own log line wins over the configured jar
        await drv.game_version()


async def test_harness_reports_an_unverified_version_as_not_configured(tmp_settings, facts):
    from rsg.core.events import EventBus
    from rsg.core.ruleset import ProcessRole, Ruleset, RunMode
    from rsg.validation.evidence import EvidenceStore
    from rsg.validation.harness import ValidationHarness

    s = FakeServer()
    drv = await drive(s, game_version=None)
    h = ValidationHarness(settings=tmp_settings, ruleset=Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR), bus=EventBus(), driver=drv, facts=facts, overlays=None, evidence=EvidenceStore(tmp_settings.paths.runs_dir / "validation"))
    rep = await h.run("V03", write=False)
    assert rep.status == "not_configured" and "game version" in rep.detail
    assert not any(c.startswith(("summon", "gamerule", "difficulty easy")) for c in s.log)  # nothing touched the world
