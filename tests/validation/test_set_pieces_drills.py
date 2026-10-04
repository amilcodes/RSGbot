"""Set pieces, recovery drills, the trial engine and ground-truth checks."""

import pytest

from rsg.core.catalogs import load_benchmarks
from rsg.core.errors import NotConfigured
from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.knowledge import load_phase_table
from rsg.core.outcome import Outcome
from rsg.core.provenance import Provenance
from rsg.core.skill import SkillRegistry, SkillSpec
from rsg.core.stamp import Stamp
from rsg.core.testing import build_test_harness
from rsg.validation.checks import CheckKind, GroundTruthCheck, count_items_in_snbt, evaluate_check
from rsg.validation.drills import BANKED_ITEMS, DrillRunner, build_drills, drill_ids
from rsg.validation.events import RecoveryDrillFinished, SetPieceTrialFinished
from rsg.validation.lab import Lab
from rsg.validation.scenarios import get_scenario
from rsg.validation.results import FactDecision
from rsg.validation.set_pieces import PORTAL_CAST, SET_PIECE_IDS, SetPieceRunner, build_set_pieces, portal_frame
from rsg.validation.trials import AttemptContext, AttemptReport, SkillSubject, TrialRecord, AttemptRecord, min_trials_for, score_trials, set_piece_target
from rsg.validation.testing import FakeServer, FakeServerController, ScriptedSubject, connected_fake_driver, validator_tokens


def test_set_piece_specs_come_from_data(facts):
    specs = build_set_pieces(facts)
    assert tuple(specs) == SET_PIECE_IDS
    table = load_phase_table()
    assert specs[PORTAL_CAST].time_limit_s == facts.get("portal.bucket_cast_order").conservative_value["time_box_s"]
    pearls = next(i.min for i in table.phase("pearls").exit_gate.items if i.item == "minecraft:ender_pearl")
    assert specs["booth_barter"].checks[0].count == pearls
    assert specs["spawner_bunker"].time_limit_s == table.phase("fortress").budget_minutes["blazes"][1] * 60
    assert all(s.validation_ids and s.practice_scenario and s.sim_scenario for s in specs.values())
    assert set_piece_target() == load_benchmarks()["pass_bars"]["set_piece_pass_rate_after_retries_min"] == 0.99
    assert min_trials_for(0.99) == 100


def test_portal_frame_geometry():
    frame, interior = portal_frame((0, 64, 0))
    assert len(frame) == 10 and len(interior) == 6
    assert not {tuple(c) for c in frame} & {tuple(c) for c in interior}
    assert {c[2] for c in frame + interior} == {-2}


def builder(server):
    """A scripted subject that casts a perfect portal at the given site (ground truth decides)."""

    def act(ctx: AttemptContext):
        for x, y, z in ctx.anchors["frame"]:
            server.set_block(x, y, z, "obsidian")
        for x, y, z in ctx.anchors["portal_interior"]:
            server.set_block(x, y, z, "nether_portal")
        return AttemptReport(status="succeeded")

    return act


async def test_portal_cast_trials_are_judged_by_ground_truth(facts, tmp_path):
    _, tokens = validator_tokens()
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens)
    from rsg.core.events import EventBus, MemorySink
    from rsg.validation.evidence import EvidenceStore

    bus = EventBus()
    sink = MemorySink()
    bus.add_sink(sink)
    runner = SetPieceRunner(drv, ScriptedSubject(builder(s)), facts, bus=bus, evidence=EvidenceStore(tmp_path))
    score, records = await runner.run(PORTAL_CAST, trials=3)
    assert score.trials == 3 and score.passes_after_retries == 3 and score.first_try_passes == 3
    assert score.meets_target is None  # 3 trials cannot show 99%
    obs = records[0].attempts[0].observed
    assert len(obs["placements"]) == 10 and {p["result"] for p in obs["placements"]} == {"obsidian"}
    assert len(sink.of(SetPieceTrialFinished)) == 3 and (tmp_path / PORTAL_CAST).is_dir()
    # a subject that only claims success is not credited
    liar = SetPieceRunner(drv, ScriptedSubject(lambda ctx: AttemptReport(status="succeeded")), facts)
    score2, rec2 = await liar.run(PORTAL_CAST, trials=2)
    assert score2.passes_after_retries == 0 and len(rec2[0].attempts) == 3  # 1 + max_retries


async def test_set_pieces_need_a_subject_and_capabilities(facts):
    _, tokens = validator_tokens()
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens)
    with pytest.raises(NotConfigured):
        await SetPieceRunner(drv, None, facts).run(PORTAL_CAST, trials=1)
    with pytest.raises(NotConfigured):  # the dragon set piece needs fresh worlds
        await SetPieceRunner(drv, ScriptedSubject(lambda c: None), facts).run("sitting_dragon_fight", trials=1)


async def test_dragon_setup_refuses_without_a_dragon(facts):
    _, tokens = validator_tokens()
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens, controller=FakeServerController(s))
    score, recs = await SetPieceRunner(drv, ScriptedSubject(lambda c: None), facts).run("sitting_dragon_fight", trials=1)
    assert recs[0].setup_error and "ender dragon" in recs[0].setup_error and score.passes_after_retries == 0 and score.setup_errors == 1


async def test_v01_through_the_set_piece(facts):
    _, tokens = validator_tokens()
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens)
    sc = get_scenario("V01")
    run = await sc.run(drv, facts=facts, subject=ScriptedSubject(builder(s)))
    v = sc.evaluate([run], facts)
    assert v.fact("portal.bucket_cast_order").decision is FactDecision.VALIDATED and v.passed is True
    assert v.fact("fluid.mixing").decision is FactDecision.VALIDATED


def test_scoring_math():
    def rec(i, passes):
        return TrialRecord(spec_id="x", trial=i, run_id=str(i), attempts=tuple(AttemptRecord(attempt=a, subject_status="s", passed=p, judged=True, ticks=100) for a, p in enumerate(passes)))

    records = [rec(i, [True]) for i in range(98)] + [rec(98, [False, True]), rec(99, [False, False, False])]
    sc = score_trials("x", records)
    assert sc.trials == 100 and sc.passes_after_retries == 99 and sc.first_try_passes == 98
    assert sc.meets_target is True and sc.rate_after_retries == 0.99 and sc.median_ticks_to_pass == 100
    assert score_trials("x", records[:-2] + [rec(98, [False]), rec(99, [False])]).meets_target is False
    assert score_trials("x", []).rate_after_retries is None


class OkSkill:
    def __init__(self, name):
        self.spec = SkillSpec(name=name, summary="test", default_tick_budget=20, max_tick_budget=40)

    async def run(self, ctx):
        ev = Evidence(kind=EvidenceKind.STATE, provenance=Provenance.SIM, stamp=Stamp(tick=0, wall=0.0), source="t", summary="ok")
        return Outcome.succeeded(ctx.call, [ev])

    async def safe_idle(self, ctx):
        return None


class FailSkill(OkSkill):
    async def run(self, ctx):
        return Outcome.failed(ctx.call, "core.verification_failed")


async def test_skill_subject_runs_registered_skills_in_order():
    h = build_test_harness()
    reg = SkillRegistry()
    reg.register(OkSkill("portal.cast"))
    reg.register(FailSkill("portal.light"))
    subj = SkillSubject(reg, h.context)
    ctx = AttemptContext(spec_id="p", kind="set_piece", trial=0, attempt=0, skills=("portal.cast", "portal.light"), anchors={}, kit={}, time_limit_ticks=100)
    rep = await subj.attempt(ctx)
    assert rep.status == "failed" and [o["skill"] for o in rep.outcomes] == ["portal.cast", "portal.light"]
    missing = await subj.attempt(ctx.model_copy(update={"skills": ("portal.prepare_pool",)}))
    assert missing.status == "unavailable"


def test_drills_match_benchmarks(facts):
    specs = build_drills(facts)
    assert tuple(specs) == drill_ids() == tuple(load_benchmarks()["recovery_drills"])
    assert specs["forced_death_nether"].time_limit_s == facts.num("items.despawn_ticks_loaded") / 20
    assert all(s.kind == "drill" for s in specs.values())


async def test_forced_death_drill_on_the_fake_world(facts):
    _, tokens = validator_tokens()
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens)

    def recover(ctx):
        assert "kit" not in ctx.anchors and "deaths_before" not in ctx.anchors and "bed" in ctx.anchors
        for item, n in ctx.kit.items():
            s.player.inventory[item] += n
        return AttemptReport(status="succeeded")

    from rsg.core.events import EventBus, MemorySink

    bus = EventBus()
    sink = MemorySink()
    bus.add_sink(sink)
    runner = DrillRunner(drv, ScriptedSubject(recover), facts, bus=bus)
    score, recs = await runner.run("forced_death_overworld", trials=2)
    assert score.passes_after_retries == 2 and recs[0].anchors["deaths_before"] == 0
    assert len(sink.of(RecoveryDrillFinished)) == 2
    lazy = DrillRunner(drv, ScriptedSubject(lambda c: AttemptReport(status="succeeded")), facts)
    score2, _ = await lazy.run("forced_death_overworld", trials=1)
    assert score2.passes_after_retries == 0


async def test_destroyed_chest_drill_accepts_a_reported_bank(facts):
    _, tokens = validator_tokens()
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens)

    def rebank(ctx):
        x, y, z = ctx.anchors["old_chest"]
        items = ",".join(f'{{Slot:{i}b,id:"{k}",Count:{v}b}}' for i, (k, v) in enumerate(BANKED_ITEMS.items()))
        s.set_block(x + 1, y, z, f"chest{{Items:[{items}]}}")
        return AttemptReport(status="succeeded", anchors={"bank_chest": [x + 1, y, z]})

    score, recs = await DrillRunner(drv, ScriptedSubject(rebank), facts).run("destroyed_chest", trials=1)
    assert score.passes_after_retries == 1, recs[0].attempts[0].checks


async def test_checks_fail_closed():
    _, tokens = validator_tokens()
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens)
    lab = Lab(drv)
    r = await evaluate_check(GroundTruthCheck(kind=CheckKind.BLOCKS_ARE, anchor="frame", block="obsidian"), lab, {})
    assert r.passed is None
    r = await evaluate_check(GroundTruthCheck(kind=CheckKind.NO_NEW_DEATH), lab, {})
    assert r.passed is None
    r = await evaluate_check(GroundTruthCheck(kind=CheckKind.ITEM_GAIN_AT_LEAST, item="minecraft:ender_pearl", count=1), lab, {"baseline_items": {"minecraft:ender_pearl": 0}})
    assert r.passed is False
    s.add_entity("ender_dragon", [0, 70, 0], "minecraft:the_end")
    from rsg.core.units import Dimension
    from rsg.validation import commands as C

    r = await evaluate_check(GroundTruthCheck(kind=CheckKind.ENTITY_ABSENT, selector=C.selector("@e", type="ender_dragon"), dimension=Dimension.END), lab, {})
    assert r.passed is False
    s.player.advancements.add("minecraft:end/kill_dragon")
    r = await evaluate_check(GroundTruthCheck(kind=CheckKind.ADVANCEMENT, advancement="minecraft:end/kill_dragon"), lab, {})
    assert r.passed is True
    any_of = GroundTruthCheck(kind=CheckKind.ANY_OF, any_of=(GroundTruthCheck(kind=CheckKind.BLOCKS_ARE, anchor="missing", block="chest"), GroundTruthCheck(kind=CheckKind.ALIVE)))
    assert (await evaluate_check(any_of, lab, {})).passed is True
    s.on_command(r"Pos$", lambda srv, m: "garbage")
    r = await evaluate_check(GroundTruthCheck(kind=CheckKind.PLAYER_NEAR, anchor="a", radius=3), lab, {"a": [0, 0]})
    assert r.passed is None


def test_count_items_in_snbt():
    text = 'x has the following block data: [{Slot: 0b, id: "minecraft:ender_pearl", Count: 12b}, {Slot: 1b, id: "minecraft:ender_pearl", Count: 4b, tag: {Damage: 0}}, {Slot: 2b, id: "minecraft:dirt", Count: 64b}]'
    assert count_items_in_snbt(text, "ender_pearl") == 16 and count_items_in_snbt(text, "minecraft:dirt") == 64
    assert count_items_in_snbt("[]", "ender_pearl") == 0
