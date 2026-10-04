"""verify-run detects every class of mismatch between log, world, evaluator, hashes and video."""

import pytest

from rsg.core.records import AttemptOutcome
from rsg.core.ruleset import Ruleset, RunMode, TimingTier
from rsg.eval.evaluator import EvaluatorReport, SpeedRunIgtRecord, StateTimelineSummary, VideoProbeResult
from rsg.eval.logs import LoggedEvent
from rsg.eval.sources import AdvancementTruth, OracleOrigin, PlayerTruth, StatsTruth, WorldTruth
from rsg.eval.testing import SOURCE_HASH, RunLogBuilder, death, make_attempt, make_manifest
from rsg.eval.verify_run import CheckStatus, VerifyInputs, VerifyPolicy, apply_verification, declaration_hash_line, verify_run

RUN = "run-1"
IGT = 3600.0
RUN_DIR = "/runs/run-1"
GUARDS = {"mode": "ruleset_pause", "role": "evaluator", "fs_guard_roots": [RUN_DIR], "import_guard": ["rsg.strategist"], "locked": True}
DEFAULT_GEN = dict(
    version_name="1.16.1",
    generate_features=True,
    bonus_chest=False,
    overworld_generator_type="minecraft:noise",
    overworld_generator_settings="minecraft:overworld",
    large_biomes=False,
    overworld_biome_source="minecraft:vanilla_layered",
)
ADVS = ("minecraft:story/enter_the_nether", "minecraft:nether/obtain_blaze_rod", "minecraft:story/follow_ender_eye", "minecraft:story/enter_the_end", "minecraft:end/kill_dragon")


def timeline(pauses: int = 0, exits: int = 0) -> StateTimelineSummary:
    return StateTimelineSummary(
        samples=100, transitions=4, first_inworld_wall=1000.0, last_wall=4600.0, pause_count=pauses, paused_seconds=0.0, inworld_seconds=3600.0, world_exits=exits, unknown_seconds=0.0, states_seen=("inworld_unpaused",)
    )


def good_inputs(tier: TimingTier = TimingTier.PAUSE) -> VerifyInputs:
    rs = Ruleset.ruleset_run(tier, run_id=RUN)
    manifest = make_manifest(RUN, rs)
    attempt = make_attempt(RUN, igt_s=IGT, verified=None, deaths=[death("pearls")], tier=tier)
    events = tuple(RunLogBuilder(RUN).full_run(rs.ruleset_hash(), IGT, deaths=("pearls",)).events())
    world = WorldTruth(
        origin=OracleOrigin.FIXTURE, seed=42, difficulty="easy", allow_commands=False, game_type="survival", hardcore=False, game_rules={"keepInventory": "false"}, dragon_killed=True, practice_marker=False, **DEFAULT_GEN
    )
    adv = {a: AdvancementTruth(id=a, done=True, criteria={"c": "2026-10-04 12:30:00 +0000"}) for a in ADVS}
    stats = StatsTruth(origin=OracleOrigin.FIXTURE, values={"minecraft:custom": {"minecraft:deaths": 1, "minecraft:leave_game": 0, "minecraft:play_one_minute": int(IGT * 20)}})
    rec = SpeedRunIgtRecord(final_igt_ms=int(IGT * 1000), final_rta_ms=int(IGT * 1000) + 5000, is_completed=True)
    report = EvaluatorReport(run_id=RUN, mode=rs.mode.value, ruleset_hash="x", started_wall=0, ended_wall=3700, termination_reason="stop_requested", timeline=timeline(), igt_record=rec, video=None, guards=GUARDS)
    return VerifyInputs(
        manifest=manifest,
        attempt=attempt,
        events=events,
        world=world,
        player=PlayerTruth(origin=OracleOrigin.FIXTURE, seen_credits=True),
        advancements=adv,
        stats=stats,
        evaluator_report=report,
        sink_chain_problems=(),
        video=VideoProbeResult(path="v.mkv", duration_s=IGT + 3, frames=1, fps=1),
        expected_source_hash=SOURCE_HASH,
        expected_config_hash="c" * 64,
        declaration_markdown=rs.declaration_markdown(),
        expected_run_id=RUN,
        agent_run_log_dir=RUN_DIR,
    )


def status(report, cid):
    return report.by_id(cid).status


def test_consistent_run_verifies():
    rep = verify_run(good_inputs())
    assert rep.failures == [] and rep.unavailable_required == []
    assert rep.verified is True and rep.seed == "42" and rep.official_igt_seconds == IGT


def test_realtime_consistent_run_verifies():
    assert verify_run(good_inputs(TimingTier.REALTIME)).verified is True


def mutate(**kw) -> VerifyInputs:
    return good_inputs().model_copy(update=kw)


@pytest.mark.parametrize(
    "change,check",
    [
        (lambda i: {"stats": i.stats.model_copy(update={"values": {"minecraft:custom": {"minecraft:deaths": 3}}})}, "deaths_recorded"),
        (lambda i: {"world": i.world.model_copy(update={"dragon_killed": False})}, "dragon_killed"),
        (lambda i: {"world": i.world.model_copy(update={"difficulty": "normal"})}, "difficulty_declared"),
        (lambda i: {"world": i.world.model_copy(update={"version_name": "1.16.5"})}, "game_version"),
        (lambda i: {"igt_record": SpeedRunIgtRecord(final_igt_ms=int(IGT * 1000), is_completed=True, mc_version="1.17")}, "game_version"),
        (lambda i: {"manifest": i.manifest.model_copy(update={"game_version": "1.15.2"})}, "manifest_game_version"),
        (lambda i: {"world": i.world.model_copy(update={"bonus_chest": True})}, "default_worldgen"),
        (lambda i: {"world": i.world.model_copy(update={"generate_features": False})}, "default_worldgen"),
        (lambda i: {"world": i.world.model_copy(update={"overworld_generator_settings": "minecraft:amplified"})}, "default_worldgen"),
        (lambda i: {"world": i.world.model_copy(update={"overworld_generator_type": "minecraft:flat"})}, "default_worldgen"),
        (lambda i: {"world": i.world.model_copy(update={"large_biomes": True})}, "default_worldgen"),
        (lambda i: {"expected_run_id": "run-other"}, "run_id_matches_evaluator"),
        (lambda i: {"expected_run_id": "run-other"}, "evaluator_run_id"),
        (lambda i: {"expected_mode": RunMode.RULESET_REALTIME}, "ruleset_mode"),
        (lambda i: {"evaluator_report": i.evaluator_report.model_copy(update={"mode": "ruleset_realtime"})}, "ruleset_mode"),
        (lambda i: {"evaluator_report": i.evaluator_report.model_copy(update={"guards": {"mode": "ruleset_pause", "import_guard": []}})}, "evaluator_isolation"),
        (lambda i: {"agent_run_log_dir": "/elsewhere/run-1"}, "evaluator_isolation"),
        (lambda i: {"stats": i.stats.model_copy(update={"values": {"minecraft:custom": {"minecraft:deaths": 1, "minecraft:play_one_minute": int((IGT + 3600) * 20)}}})}, "world_ticks_match_igt"),
        (lambda i: {"world": i.world.model_copy(update={"allow_commands": True})}, "commands_disabled"),
        (lambda i: {"world": i.world.model_copy(update={"game_type": "creative"})}, "survival"),
        (lambda i: {"world": i.world.model_copy(update={"game_rules": {"keepInventory": "true"}})}, "keep_inventory_off"),
        (lambda i: {"world": i.world.model_copy(update={"practice_marker": True})}, "no_practice_mod"),
        (lambda i: {"previous_seeds": frozenset({"42"})}, "seed_fresh"),
        (lambda i: {"manifest": i.manifest.model_copy(update={"ruleset_hash": "0" * 64})}, "ruleset_hash"),
        (lambda i: {"expected_source_hash": "b" * 64}, "source_unchanged"),
        (lambda i: {"manifest": i.manifest.model_copy(update={"frozen_build": False})}, "source_unchanged"),
        (lambda i: {"attempt": i.attempt.model_copy(update={"source_hash": "d" * 64})}, "source_unchanged"),
        (lambda i: {"expected_config_hash": "e" * 64}, "config_hash"),
        (lambda i: {"declaration_markdown": "# some other declaration"}, "declaration_hash"),
        (lambda i: {"events": i.events[:3] + i.events[4:]}, "event_log_integrity"),
        (lambda i: {"events": i.events[1:]}, "event_log_integrity"),
        (lambda i: {"events": i.events[:-1]}, "event_log_integrity"),
        (lambda i: {"attempt": i.attempt.model_copy(update={"outcome": AttemptOutcome.STALLED})}, "outcome_consistent"),
        (lambda i: {"attempt": i.attempt.model_copy(update={"option_set_log": None})}, "option_sets_logged"),
        (lambda i: {"advancements": {k: v for k, v in i.advancements.items() if k != "minecraft:story/enter_the_end"}}, "milestones_match_advancements"),
        (lambda i: {"advancements": {k: v.model_copy(update={"criteria": {"c": "2026-10-01 08:00:00 +0000"}}) for k, v in i.advancements.items()}}, "world_fresh"),
        (lambda i: {"stats": i.stats.model_copy(update={"values": {"minecraft:custom": {"minecraft:deaths": 1, "minecraft:leave_game": 3}}})}, "no_save_and_quit"),
        (lambda i: {"player": PlayerTruth(origin=OracleOrigin.FIXTURE, seen_credits=False)}, "credits_reached"),
        (lambda i: {"igt_record": SpeedRunIgtRecord(final_igt_ms=int(IGT * 1000), is_completed=True, open_lan=12345)}, "official_igt"),
        (lambda i: {"igt_record": SpeedRunIgtRecord(final_igt_ms=int(IGT * 1000), is_completed=False)}, "official_igt"),
        (lambda i: {"igt_record": SpeedRunIgtRecord(final_igt_ms=int(95 * 60 * 1000), is_completed=True)}, "cap_consistent"),
        (lambda i: {"evaluator_report": i.evaluator_report.model_copy(update={"timeline": timeline(exits=1)})}, "no_world_exit"),
        (lambda i: {"evaluator_report": i.evaluator_report.model_copy(update={"timeline": timeline(pauses=4)})}, "evaluator_pauses"),
        (lambda i: {"evaluator_report": i.evaluator_report.model_copy(update={"run_id": "other"})}, "evaluator_run_id"),
        (lambda i: {"video": VideoProbeResult(path="v", duration_s=600, frames=1, fps=1)}, "video_full_duration"),
        (lambda i: {"sink_chain_problems": ("line 2: hash mismatch",)}, "evaluator_sink_chain"),
    ],
)
def test_mismatch_rejects(change, check):
    base = good_inputs()
    rep = verify_run(base.model_copy(update=change(base)))
    assert status(rep, check) is CheckStatus.FAIL, rep.by_id(check)
    assert rep.verified is False


def test_option_chosen_outside_offered_set():
    i = good_inputs()
    evs = list(i.events)
    k = next(n for n, e in enumerate(evs) if e.kind == "arbiter_decided")
    evs[k] = evs[k].model_copy(update={"data": {**evs[k].data, "chosen": "survival.surprise"}})
    rep = verify_run(i.model_copy(update={"events": tuple(evs)}))
    assert status(rep, "option_sets_logged") is CheckStatus.FAIL


def test_decision_without_option_set():
    i = good_inputs()
    evs = [e for e in i.events if e.kind != "option_set_offered"]
    evs = [e.model_copy(update={"seq": n + 1}) for n, e in enumerate(evs)]
    rep = verify_run(i.model_copy(update={"events": tuple(evs)}))
    assert "no preceding option set" in rep.by_id("option_sets_logged").detail


def test_realtime_pause_is_a_violation():
    i = good_inputs(TimingTier.REALTIME)
    att = i.attempt.model_copy(update={"timing": i.attempt.timing.model_copy(update={"pause_count": 1})})
    rep = verify_run(i.model_copy(update={"attempt": att, "evaluator_report": i.evaluator_report.model_copy(update={"timeline": timeline(pauses=1)})}))
    assert status(rep, "realtime_no_pauses") is CheckStatus.FAIL and rep.verified is False
    # only the evaluator saw it
    rep = verify_run(i.model_copy(update={"evaluator_report": i.evaluator_report.model_copy(update={"timeline": timeline(pauses=1)})}))
    assert status(rep, "realtime_no_pauses") is CheckStatus.FAIL
    # without State Output (requirement relaxed) the agent's own record still rejects it
    relaxed = VerifyPolicy(require_state_output=False)
    no_tl = i.evaluator_report.model_copy(update={"timeline": None})
    rep = verify_run(i.model_copy(update={"attempt": att, "evaluator_report": no_tl}), relaxed)
    assert status(rep, "realtime_no_pauses") is CheckStatus.FAIL and rep.verified is False
    # a pause_started event in the log alone is enough
    rs = Ruleset.ruleset_run(TimingTier.REALTIME, run_id=RUN)
    pause_ev = next(e for e in RunLogBuilder(RUN).start(rs.ruleset_hash()).paused(10, 2.0).events() if e.kind == "pause_started")
    logged = list(i.events)
    logged.insert(2, pause_ev)
    logged = tuple(e.model_copy(update={"seq": n + 1}) for n, e in enumerate(logged))
    rep = verify_run(i.model_copy(update={"events": logged}))
    assert status(rep, "realtime_no_pauses") is CheckStatus.FAIL and "pause_started" in rep.by_id("realtime_no_pauses").detail


def test_pause_tier_has_no_realtime_check():
    assert all(c.id != "realtime_no_pauses" for c in verify_run(good_inputs()).checks)


def test_cap_boundary_disagreement_is_a_warning():
    i = good_inputs()
    cap_s = i.attempt.timing.igt_cap_minutes * 60.0
    att = i.attempt.model_copy(update={"timing": i.attempt.timing.model_copy(update={"igt_seconds": cap_s - 1, "over_cap": False})})
    rec = SpeedRunIgtRecord(final_igt_ms=int((cap_s + 1) * 1000), is_completed=True)
    stats = i.stats.model_copy(update={"values": {"minecraft:custom": {"minecraft:deaths": 1, "minecraft:leave_game": 0, "minecraft:play_one_minute": int((cap_s + 1) * 20)}}})
    rep = verify_run(i.model_copy(update={"attempt": att, "igt_record": rec, "stats": stats}))
    assert status(rep, "cap_consistent") is CheckStatus.WARN and not rep.by_id("cap_consistent").required
    assert rep.verified is True
    assert apply_verification(att, rep, igt_record=rec).timing.over_cap is True


def test_campaign_declaration_hash_is_accepted():
    i = good_inputs()
    template = Ruleset.ruleset_run(TimingTier.PAUSE, run_id="campaign:c1")
    md = template.declaration_markdown() + "\n- " + declaration_hash_line(template) + "\n"
    rep = verify_run(i.model_copy(update={"declaration_markdown": md}))
    assert status(rep, "declaration_hash") is CheckStatus.PASS and rep.by_id("declaration_hash").evidence["matched"] == "campaign"
    other = Ruleset.ruleset_run(TimingTier.PAUSE, run_id="campaign:c1", igt_cap_minutes=60)
    rep = verify_run(i.model_copy(update={"declaration_markdown": "- " + declaration_hash_line(other)}))
    assert status(rep, "declaration_hash") is CheckStatus.FAIL


def test_missing_config_hash_or_declaration_is_unverifiable():
    rep = verify_run(good_inputs().model_copy(update={"expected_config_hash": None}))
    assert rep.verified is None and status(rep, "config_hash") is CheckStatus.UNAVAILABLE and rep.by_id("config_hash").required
    rep = verify_run(good_inputs().model_copy(update={"declaration_markdown": None}))
    assert rep.verified is None and rep.by_id("declaration_hash").required
    relaxed = VerifyPolicy(require_config_hash=False, require_declaration=False)
    assert verify_run(good_inputs().model_copy(update={"expected_config_hash": None, "declaration_markdown": None}), relaxed).verified is True


def test_unknown_worldgen_or_guards_are_unverifiable():
    i = good_inputs()
    rep = verify_run(i.model_copy(update={"world": i.world.model_copy(update={"bonus_chest": None})}))
    assert rep.verified is None and status(rep, "default_worldgen") is CheckStatus.UNAVAILABLE
    rep = verify_run(i.model_copy(update={"evaluator_report": i.evaluator_report.model_copy(update={"guards": {}})}))
    assert rep.verified is None and status(rep, "evaluator_isolation") is CheckStatus.UNAVAILABLE
    assert verify_run(i).run_id == RUN


def test_dragon_killed_in_world_but_attempt_says_failed():
    i = good_inputs()
    att = i.attempt.model_copy(update={"outcome": AttemptOutcome.TIMEOUT_CAP})
    rep = verify_run(i.model_copy(update={"attempt": att}))
    assert status(rep, "dragon_killed") is CheckStatus.FAIL


def test_failed_attempt_consistent_with_world_verifies():
    rs = Ruleset.ruleset_run(TimingTier.PAUSE, run_id=RUN)
    i = good_inputs()
    events = tuple(RunLogBuilder(RUN).full_run(rs.ruleset_hash(), IGT, outcome=AttemptOutcome.STALLED).events())
    att = make_attempt(RUN, outcome=AttemptOutcome.STALLED, igt_s=IGT, verified=None, phases_reached=4)
    adv = {a: i.advancements[a] for a in ADVS[:2]}
    rep = verify_run(
        i.model_copy(
            update={
                "events": events,
                "attempt": att,
                "advancements": adv,
                "world": i.world.model_copy(update={"dragon_killed": False}),
                "stats": i.stats.model_copy(update={"values": {"minecraft:custom": {"minecraft:deaths": 0, "minecraft:play_one_minute": int(IGT * 20)}}}),
                "igt_record": SpeedRunIgtRecord(final_igt_ms=int(IGT * 1000), is_completed=False),
            }
        )
    )
    assert rep.verified is True, rep.failures
    assert status(rep, "dragon_killed") is CheckStatus.SKIPPED


def test_missing_evidence_is_unverifiable_never_verified():
    rep = verify_run(good_inputs().model_copy(update={"video": None}))
    assert rep.verified is None and status(rep, "video_full_duration") is CheckStatus.UNAVAILABLE
    rep = verify_run(good_inputs().model_copy(update={"world": None, "advancements": None, "stats": None, "player": None}))
    assert rep.verified is None
    rep = verify_run(good_inputs().model_copy(update={"evaluator_report": None, "igt_record": None}))
    assert rep.verified is None
    relaxed = VerifyPolicy(require_video=False)
    assert verify_run(good_inputs().model_copy(update={"video": None}), relaxed).verified is True
    rep = verify_run(VerifyInputs())
    assert rep.verified is False and status(rep, "artifacts_present") is CheckStatus.FAIL


def test_warnings_do_not_reject():
    i = good_inputs()
    att = i.attempt.model_copy(update={"timing": i.attempt.timing.model_copy(update={"igt_seconds": IGT + 500})})
    stats = i.stats.model_copy(update={"values": {"minecraft:custom": {"minecraft:deaths": 1, "minecraft:play_one_minute": 10}}})
    rep = verify_run(i.model_copy(update={"attempt": att, "stats": stats}))
    assert status(rep, "agent_igt_estimate") is CheckStatus.WARN and status(rep, "world_ticks_match_igt") is CheckStatus.WARN
    assert rep.verified is True


def test_missed_advancement_credit_is_a_warning():
    i = good_inputs()
    evs = [e for e in i.events if not (e.kind == "milestone_reached" and e.get("milestone_id") == "fortress.rods_7")]
    evs = tuple(e.model_copy(update={"seq": n + 1}) for n, e in enumerate(evs))
    rep = verify_run(i.model_copy(update={"events": evs}))
    assert status(rep, "milestones_match_advancements") is CheckStatus.WARN and rep.verified is True


def test_not_configured_attempt_must_credit_nothing():
    rs = Ruleset.ruleset_run(TimingTier.PAUSE, run_id=RUN)
    b = RunLogBuilder(RUN).start(rs.ruleset_hash()).milestone("ow.logs", "overworld_kit", 5).end(AttemptOutcome.NOT_CONFIGURED, 5)
    att = make_attempt(RUN, outcome=AttemptOutcome.NOT_CONFIGURED, igt_s=5, verified=None)
    rep = verify_run(good_inputs().model_copy(update={"events": tuple(b.events()), "attempt": att}))
    assert status(rep, "not_configured_credits_nothing") is CheckStatus.FAIL


def test_ruleset_violation_attempts_warn():
    i = good_inputs()
    extra = LoggedEvent(kind="ruleset_violation_attempt", seq=None, run_id=RUN, data={"detail": "chat key"})
    evs = list(i.events[:-1]) + [extra, i.events[-1]]
    evs = tuple(e.model_copy(update={"seq": n + 1}) for n, e in enumerate(evs))
    rep = verify_run(i.model_copy(update={"events": evs}))
    assert status(rep, "ruleset_violation_attempts") is CheckStatus.WARN and rep.verified is True


def test_apply_verification_fills_seed_and_official_timing():
    i = good_inputs()
    rep = verify_run(i)
    rec = SpeedRunIgtRecord(final_igt_ms=700_000, final_rta_ms=760_000, is_completed=True)
    out = apply_verification(i.attempt, rep, igt_record=rec, paused_seconds=30.0)
    assert out.seed == "42" and out.verified is True
    assert out.timing.igt_source == "speedrunigt_record" and out.timing.igt_seconds == 700.0
    assert out.timing.retime_applies and out.timing.retimed_igt_seconds == pytest.approx(730.0)
    assert "agent_igt_estimate_s=3600.000" in out.notes
    plain = apply_verification(i.attempt, rep)
    assert plain.timing == i.attempt.timing and plain.seed == "42"
