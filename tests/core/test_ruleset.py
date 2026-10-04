import pytest
from pydantic import ValidationError

from rsg.core.errors import CapabilityError, PrivilegedChannelForbidden, RulesetViolation
from rsg.core.provenance import Provenance
from rsg.core.ruleset import (
    HUMAN_ANALOGOUS,
    CalculatorMode,
    CapabilityToken,
    Channel,
    Difficulty,
    PrivilegedAdapter,
    ProcessRole,
    ResetRegime,
    Ruleset,
    RunMode,
    TimingTier,
    default_igt_cap_minutes,
    install_ruleset,
    retimed_igt_seconds,
    verify_token,
)

PRIVILEGED = {
    Channel.INPUT_PROTOCOL,
    Channel.MINEFLAYER_STATE_LOS,
    Channel.MINEFLAYER_STATE_FULL,
    Channel.SIM_STATE,
    Channel.WORLD_FILES,
    Channel.LOG_FILES,
    Channel.RCON,
    Channel.COMMANDS,
    Channel.STATE_OUTPUT,
    Channel.SPEEDRUN_IGT_RECORD,
    Channel.SEED,
    Channel.SYNC_STEPPING,
    Channel.TEACHER_LABELS,
    Channel.RUN_LOG_READ,
    Channel.LESSON_PROMOTE,
    Channel.FACT_WRITE,
}


class FakeStateBridge(PrivilegedAdapter):
    REQUIRED_CHANNELS = (Channel.MINEFLAYER_STATE_LOS, Channel.INPUT_PROTOCOL)


@pytest.mark.parametrize("tier", [TimingTier.PAUSE, TimingTier.REALTIME])
def test_ruleset_agent_gets_only_human_analogous_channels(tier):
    rs = Ruleset.ruleset_run(tier)
    assert rs.mode.is_ruleset
    assert rs.allowed_channels == HUMAN_ANALOGOUS
    for ch in PRIVILEGED | {Channel.CLIPBOARD_F3C}:
        assert not rs.allows(ch)
        with pytest.raises(PrivilegedChannelForbidden):
            rs.require(ch)


def test_f3c_clipboard_only_when_declared():
    strict = Ruleset.ruleset_run(TimingTier.PAUSE)
    assert strict.calculator_mode is CalculatorMode.STRICT_PIXEL  # strict pixel is the default
    assert not strict.allows(Channel.CLIPBOARD_F3C)
    parity = Ruleset.ruleset_run(TimingTier.PAUSE, calculator_mode=CalculatorMode.F3C_CLIPBOARD)
    assert parity.allows(Channel.CLIPBOARD_F3C)
    assert parity.require(Channel.CLIPBOARD_F3C).channel is Channel.CLIPBOARD_F3C


def test_two_axes_and_declared_fields():
    rs = Ruleset.ruleset_run(TimingTier.REALTIME, reset_regime=ResetRegime.PIXEL_SEED_SELECTION)
    assert rs.timing_tier is TimingTier.REALTIME
    assert rs.reset_regime is ResetRegime.PIXEL_SEED_SELECTION
    assert rs.difficulty is Difficulty.EASY
    assert rs.mode is RunMode.RULESET_REALTIME
    assert not rs.pauses_allowed
    assert Ruleset.ruleset_run(TimingTier.PAUSE).pauses_allowed


def test_declared_igt_caps():
    assert default_igt_cap_minutes(TimingTier.PAUSE) == 90.0
    assert default_igt_cap_minutes(TimingTier.REALTIME) == 60.0
    assert Ruleset.ruleset_run(TimingTier.PAUSE).igt_cap_minutes == 90.0


def test_ruleset_validation_rejects_inconsistent_declarations():
    with pytest.raises(ValidationError):
        Ruleset(mode=RunMode.RULESET_PAUSE, role=ProcessRole.AGENT, timing_tier=TimingTier.REALTIME, igt_cap_minutes=90)
    with pytest.raises(ValidationError):
        Ruleset(
            mode=RunMode.RULESET_PAUSE, role=ProcessRole.AGENT, timing_tier=TimingTier.PAUSE, difficulty=Difficulty.NORMAL, igt_cap_minutes=90
        )
    with pytest.raises(ValidationError):
        Ruleset(mode=RunMode.RULESET_PAUSE, role=ProcessRole.TEACHER, timing_tier=TimingTier.PAUSE, igt_cap_minutes=90)
    with pytest.raises(ValidationError):
        Ruleset(mode=RunMode.OFFLINE_SIM, role=ProcessRole.TEST, timing_tier=TimingTier.PAUSE, game_version="1.16.5", igt_cap_minutes=90)


def test_ruleset_is_frozen():
    rs = Ruleset.ruleset_run()
    with pytest.raises(ValidationError):
        rs.mode = RunMode.REHEARSAL  # type: ignore[misc]


def test_capability_tokens_cannot_be_forged():
    with pytest.raises(CapabilityError):
        CapabilityToken(channel=Channel.WORLD_FILES, ruleset_hash="x", mode=RunMode.TEACHER, role=ProcessRole.TEACHER)


def test_privileged_adapter_refuses_ruleset_and_accepts_rehearsal():
    ruleset = Ruleset.ruleset_run(TimingTier.PAUSE)
    with pytest.raises(PrivilegedChannelForbidden):
        FakeStateBridge(ruleset.require(Channel.MINEFLAYER_STATE_LOS))
    rehearsal = Ruleset.for_mode(RunMode.REHEARSAL, ProcessRole.AGENT)
    install_ruleset(rehearsal)
    bridge = FakeStateBridge(rehearsal.require(Channel.MINEFLAYER_STATE_LOS), rehearsal.require(Channel.INPUT_PROTOCOL))
    assert bridge._capability_tokens
    with pytest.raises(CapabilityError):
        FakeStateBridge(rehearsal.require(Channel.MINEFLAYER_STATE_LOS))  # missing INPUT_PROTOCOL token


def test_token_from_other_ruleset_rejected_after_install():
    teacher = Ruleset.for_mode(RunMode.TEACHER, ProcessRole.TEACHER)
    token = teacher.require(Channel.MINEFLAYER_STATE_FULL)
    install_ruleset(Ruleset.ruleset_run(TimingTier.PAUSE))
    with pytest.raises(CapabilityError):
        verify_token(token, Channel.MINEFLAYER_STATE_FULL)


def test_install_is_idempotent_but_not_replaceable():
    rs = Ruleset.ruleset_run()
    install_ruleset(rs)
    install_ruleset(rs)
    with pytest.raises(RulesetViolation):
        install_ruleset(Ruleset.ruleset_run(TimingTier.REALTIME))


def test_sync_stepping_only_in_training():
    for mode, role in [
        (RunMode.RULESET_PAUSE, ProcessRole.AGENT),
        (RunMode.REHEARSAL, ProcessRole.AGENT),
        (RunMode.TEACHER, ProcessRole.TEACHER),
        (RunMode.VALIDATION, ProcessRole.VALIDATOR),
        (RunMode.OFFLINE_SIM, ProcessRole.TEST),
    ]:
        assert not Ruleset.for_mode(mode, role).allows(Channel.SYNC_STEPPING)
    assert Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER).allows(Channel.SYNC_STEPPING)


def test_evaluator_has_no_agent_log_access_during_run_but_does_post_run():
    during = Ruleset.ruleset_run(TimingTier.PAUSE, role=ProcessRole.EVALUATOR)
    assert during.allows(Channel.STATE_OUTPUT) and during.allows(Channel.RESULT_SINK_WRITE)
    assert not during.allows(Channel.RUN_LOG_READ)
    assert not during.allows(Channel.WORLD_FILES)
    assert not during.allows(Channel.SEED)
    post = Ruleset.for_mode(RunMode.EVAL_POSTRUN, ProcessRole.EVALUATOR)
    assert post.allows(Channel.RUN_LOG_READ) and post.allows(Channel.WORLD_FILES) and post.allows(Channel.SEED)


def test_lesson_channels():
    agent = Ruleset.ruleset_run()
    assert agent.allows(Channel.LESSON_CANDIDATE_WRITE) and agent.allows(Channel.LESSONS_READ)
    assert not agent.allows(Channel.LESSON_PROMOTE)
    reviewer = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.REVIEWER)
    assert reviewer.allows(Channel.LESSON_PROMOTE)


def test_provenance_acceptance_by_mode():
    rs = Ruleset.ruleset_run()
    assert rs.accepts_provenance(Provenance.PIXEL_OVERLAY)
    assert rs.accepts_provenance(Provenance.DEAD_RECKONED)
    for p in (Provenance.PRIVILEGED, Provenance.STATE_LOS, Provenance.SIM):
        assert not rs.accepts_provenance(p)
    assert rs.accepts_evidence(Provenance.PIXEL_HUD)
    assert not rs.accepts_evidence(Provenance.LEDGER)
    rehearsal = Ruleset.for_mode(RunMode.REHEARSAL, ProcessRole.AGENT)
    assert rehearsal.accepts_provenance(Provenance.STATE_LOS)
    assert not rehearsal.accepts_provenance(Provenance.PRIVILEGED)  # teacher labels never reach the student


def test_retime_under_13_minutes_counts_pauses():
    applies, t = retimed_igt_seconds(12 * 60.0, 120.0)
    assert applies and t == 12 * 60.0 + 120.0
    applies, t = retimed_igt_seconds(50 * 60.0, 600.0)
    assert not applies and t == 50 * 60.0


def test_declaration_states_everything_required():
    rs = Ruleset.ruleset_run(TimingTier.PAUSE, run_id="r1")
    md = rs.declaration_markdown(source_hash="abc", config_hash="def", model_ids={"strategist": "claude-opus-5-5"})
    for needle in [
        "1.16.1",
        "Easy",
        "Timing tier: pause",
        "Reset regime: no_reset",
        "Stronghold calculator: strict_pixel",
        "IGT cap: 90 minutes",
        "13 minutes",
        "console commands",
        "save-and-quit",
        "tick-rate",
        "seed",
        "One key or button event per game input",
        "world, save, log or mod-state files",
        "Source hash (frozen build): abc",
        "Config hash: def",
        "evaluator",
    ]:
        assert needle in md, needle
    rt = Ruleset.ruleset_run(TimingTier.REALTIME).declaration_markdown()
    assert "no thinking pauses" in rt
