"""Acceptance test 7 (the manifest carries the ruleset, source and config hashes) and the
attempt record built from the run's clock, accountant and MilestoneLedger."""

import json

import pytest

from rsg.core.clock import ClockAccountant, GameClock, PauseReason, PauseVariant
from rsg.core.config import PROJECT_ROOT, Settings
from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.ledger import MilestoneLedger, WriterKey
from rsg.core.provenance import Provenance
from rsg.core.records import AttemptOutcome, AttemptRecord, RunManifest, source_tree_hash
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier
from rsg.core.stamp import Stamp
from rsg.core.testing import ManualTickSource, ManualWall
from rsg.runner.manifest import RunDirectory, build_attempt_record, build_manifest, declaration, splits_from_milestones


@pytest.fixture(scope="module")
def src_hash() -> str:
    return source_tree_hash(PROJECT_ROOT)


def test_manifest_contains_ruleset_source_and_config_hashes(tmp_path, src_hash):
    rs = Ruleset.ruleset_run(TimingTier.PAUSE, run_id="m-1")
    settings = Settings.load(env={})
    m = build_manifest(rs, settings, body_kind="pixel", model_ids={"arbiter": "coded"}, guards={"locked": True}, source_hash=src_hash)
    assert m.ruleset_hash == rs.ruleset_hash()
    assert m.config_hash == settings.config_hash()
    assert m.source_hash == src_hash and len(m.source_hash) == 64
    assert m.ruleset == rs.model_dump(mode="json")
    assert m.run_id == "m-1" and m.body_kind == "pixel" and m.guards == {"locked": True}
    d = RunDirectory.for_run(tmp_path, "m-1").create()
    d.write_manifest(m)
    again = RunManifest.model_validate_json(d.manifest.read_text())
    assert again == m
    text = declaration(rs, m)
    assert f"Ruleset hash: {rs.ruleset_hash()}" in text
    assert f"Source hash (frozen build): {src_hash}" in text
    assert f"Config hash: {settings.config_hash()}" in text
    assert "Model arbiter: coded" in text


def test_source_hash_is_computed_when_not_given(src_hash):
    rs = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.AGENT, run_id="m-2")
    m = build_manifest(rs, Settings.load(env={}), body_kind="sim")
    assert m.source_hash == src_hash


def test_config_hash_changes_with_the_configuration():
    a = Settings.load(env={})
    b = Settings.load(env={"RSG__MODELS__ARBITER": "random"})
    assert a.config_hash() != b.config_hash()


@pytest.mark.parametrize("bad", ["", "../x", ".hidden", "a/b"])
def test_run_directory_refuses_unsafe_run_ids(tmp_path, bad):
    with pytest.raises(ValueError):
        RunDirectory.for_run(tmp_path, bad)


def _milestones(ticks: dict[str, int]) -> MilestoneLedger:
    key = WriterKey("supervisor")
    led = MilestoneLedger(key, RunMode.OFFLINE_SIM)
    for mid, t in ticks.items():
        ev = Evidence(kind=EvidenceKind.READING, provenance=Provenance.SIM, stamp=Stamp(tick=t, wall=t / 20.0), source="t", summary="s")
        led.record(mid, "overworld_kit", [ev], key=key, stamp=Stamp(tick=t, wall=t / 20.0))
    return led


def test_attempt_record_from_the_run(tmp_path):
    ticks = ManualTickSource()
    wall = ManualWall()
    clock = GameClock(tick_source=ticks, wall=wall)
    clock.start()
    ticks.advance(1200 * 3)
    wall.advance(200.0)
    acc = ClockAccountant(wall=wall)
    acc.begin(PauseReason.THINK_ARBITER, PauseVariant.ESC_MENU, 10)
    wall.advance(4.0)
    acc.end()
    rs = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.AGENT, run_id="a-1")
    led = _milestones({"ow.logs": 400, "ow.stone_pickaxe": 1200})
    rec = build_attempt_record(rs, outcome=AttemptOutcome.STALLED, source_hash="abc", clock=clock, accountant=acc, terminal_phase="overworld_kit", milestones=led.snapshot(), not_configured=["strategist.anthropic: export ANTHROPIC_API_KEY", "strategist.anthropic: export ANTHROPIC_API_KEY"])
    assert rec.seed is None  # never known to the agent
    assert rec.timing.igt_seconds == pytest.approx(180.0) and rec.timing.igt_source == "agent_exact"
    assert rec.timing.pause_count == 1 and rec.timing.paused_seconds == pytest.approx(4.0)
    assert rec.timing.retime_applies and rec.timing.retimed_igt_seconds == pytest.approx(184.0)
    assert [(s.milestone_id, s.igt_seconds) for s in rec.splits] == [("ow.logs", 20.0), ("ow.stone_pickaxe", 60.0)]
    assert rec.not_configured == ("strategist.anthropic: export ANTHROPIC_API_KEY",)
    d = RunDirectory.for_run(tmp_path, "a-1").create()
    d.write_attempt(rec)
    assert AttemptRecord.model_validate_json(d.attempt.read_text()) == rec
    assert json.loads(d.attempt.read_text())["regime"] == "no_reset"


def test_attempt_record_without_a_started_clock_has_zero_time():
    rs = Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.AGENT, run_id="a-2")
    rec = build_attempt_record(rs, outcome=AttemptOutcome.NOT_CONFIGURED, source_hash="x", clock=None, accountant=None)
    assert rec.timing.igt_seconds == 0.0 and rec.splits == () and rec.deaths == ()


def test_splits_skip_records_without_a_tick():
    led = _milestones({"ow.logs": 20})
    assert len(splits_from_milestones(led.snapshot())) == 1
